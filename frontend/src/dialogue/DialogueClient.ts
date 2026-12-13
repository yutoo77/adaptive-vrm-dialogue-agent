import { DIALOGUE_PURPOSES, isResponseStyle, MEMORY_FACETS, MEMORY_KINDS } from "./types";
import type { SpeechRateAdjustment } from "../speech/types";
import {
  isSpeechGapMs, parseAdaptivePolicy, parseSpeechRateAdjustment, parseSpeechStageCue, parseStageDirection,
  type AdaptivePolicy, type SpeechStageCue,
} from "./AdaptiveStage";
import type {
  AIContextTrace,
  CharacterProfile,
  DialogueCancellationResponse,
  DialogueHealth,
  DialogueOptions,
  DialogueProviderName,
  DialogueResponse,
  DialogueStreamEvent,
  DialogueTiming,
  LearningConsents,
  LearningConsentUpdate,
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
import { parseProactiveUpdate } from "./proactive";
import { isPerformancePlan } from "../types/character";

type FetchLike = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

const LEGACY_TIMING: DialogueTiming = { total_ms: 90_000, idle_ms: 30_000 };
const STREAM_CONNECT_MS = 10_000;
const TRANSPORT_GRACE_MS = 5_000;

export class DialogueApiError extends Error {
  public constructor(
    message: string,
    public readonly status: number | null = null,
    public readonly code: string | null = null,
    public readonly requestId: string | null = null,
  ) {
    super(message);
    this.name = "DialogueApiError";
  }
}

export class DialogueClient {
  private timing: { provider: DialogueProviderName; value: DialogueTiming } | undefined;

  public constructor(
    private readonly fetchImpl: FetchLike = globalThis.fetch.bind(globalThis),
    private readonly baseUrl = "/api",
    private readonly timeoutMs?: number,
  ) {}

  public async getHealth(signal?: AbortSignal): Promise<DialogueHealth> {
    const payload = await this.request("/health", { method: "GET" }, signal, 5_000);
    if (!isDialogueHealth(payload)) {
      throw new DialogueApiError("Backendから不正な接続情報が返りました。");
    }
    const timing = parseDialogueTiming(payload.dialogue_timing);
    this.timing = timing && { provider: payload.provider, value: timing };
    if (!timing && payload.dialogue_timing !== undefined) {
      const health = { ...payload };
      delete health.dialogue_timing;
      return health;
    }
    return payload;
  }

  private timingFor(options?: DialogueOptions): DialogueTiming {
    return this.timing && (!options?.expected_provider || this.timing.provider === options.expected_provider)
      ? this.timing.value : LEGACY_TIMING;
  }

  public async getLearningConsents(signal?: AbortSignal): Promise<LearningConsents> {
    return parseLearningConsents(await this.request("/learning-consents", { method: "GET" }, signal, 5_000));
  }

  public async updateLearningConsent(change: LearningConsentUpdate, signal?: AbortSignal): Promise<LearningConsents> {
    return parseLearningConsents(await this.request("/learning-consents", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(change),
    }, signal, 5_000));
  }

  public async getSemanticMemoryStatus(sessionId: string): Promise<{ status: string; saved: number }> {
    return this.getLearningStatus(sessionId, "semantic-memory");
  }

  public async getLearningStatus(
    sessionId: string, lane: "semantic-memory" | "semantic-adaptation",
  ): Promise<{ status: string; saved: number }> {
    const payload = await this.request(
      `/dialogue/sessions/${encodeURIComponent(sessionId)}/${lane}`,
      { method: "GET" }, undefined, 5_000,
    );
    if (!isRecord(payload) || typeof payload["status"] !== "string" ||
        typeof payload["saved"] !== "number" || !Number.isInteger(payload["saved"]) || payload["saved"] < 0) {
      throw new DialogueApiError("記憶整理の状態を確認できませんでした。");
    }
    return { status: payload["status"], saved: payload["saved"] };
  }

  public async stopSemanticMemory(sessionId: string, sharedTarget?: string): Promise<void> {
    const scope = sharedTarget ? `?shared_learning_target=${encodeURIComponent(sharedTarget)}` : "";
    await this.request(
      `/dialogue/sessions/${encodeURIComponent(sessionId)}/semantic-memory${scope}`,
      { method: "DELETE", keepalive: true }, undefined, 5_000,
    );
  }

  public async stopLearning(sessionId: string, lane: "semantic-memory" | "semantic-adaptation"): Promise<void> {
    await this.request(
      `/dialogue/sessions/${encodeURIComponent(sessionId)}/${lane}`,
      { method: "DELETE", keepalive: true }, undefined, 5_000,
    );
  }

  public async sendMessage(
    message: string,
    sessionId: string,
    responseStyle: ResponseStyle,
    signal?: AbortSignal,
    options?: DialogueOptions,
  ): Promise<DialogueResponse> {
    const payload = await this.request(
      "/dialogue",
      {
        method: "POST",
        headers: { "Content-Type": "application/json", ...expectedProviderHeader(options) },
        body: this.dialogueBody(message, sessionId, responseStyle, options),
      },
      signal,
      this.timeoutMs ?? this.timingFor(options).total_ms + TRANSPORT_GRACE_MS,
    );
    if (!isDialogueResponse(payload)) {
      throw new DialogueApiError("Backendから不正な応答が返りました。");
    }
    return validateDialogueExtras(payload);
  }

  public async streamMessage(
    message: string,
    sessionId: string,
    responseStyle: ResponseStyle,
    onTextDelta: (delta: string) => void,
    signal?: AbortSignal,
    options?: DialogueOptions,
    onStageCue?: (cue: SpeechStageCue) => void,
    onSpeechCadence?: (gapMs: number, adjustment?: SpeechRateAdjustment) => void,
    onTurnStagePolicy?: (policy: AdaptivePolicy) => void,
  ): Promise<DialogueResponse> {
    const controller = new AbortController();
    const abortFromParent = (): void => controller.abort(signal?.reason);
    if (signal?.aborted) abortFromParent();
    else signal?.addEventListener("abort", abortFromParent, { once: true });
    const startedAt = performance.now();
    let timing = this.timingFor(options);
    const totalMs = (): number => this.timeoutMs ?? timing.total_ms + TRANSPORT_GRACE_MS;
    const timeOut = (message: string): void => {
      controller.abort(new DialogueApiError(message, 504, "client_timeout"));
    };
    const totalTimeout = () => timeOut("応答を完了できる時間を超えました。");
    let totalTimer = globalThis.setTimeout(totalTimeout, totalMs());
    const connectTimer = globalThis.setTimeout(
      () => timeOut("Backendとの通信を開始できませんでした。"), Math.min(STREAM_CONNECT_MS, totalMs()),
    );
    let progressTimer: ReturnType<typeof globalThis.setTimeout> | undefined;
    let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
    let ended = false;
    const useLearnedBehavior = options?.use_persistent_memory !== false &&
      (options?.auto_learn_adaptation === true || options?.auto_learn_behavior === true);
    const supportsRate = Boolean(onSpeechCadence && (options?.adaptive_context === true || useLearnedBehavior));
    const supportsStagePolicy = Boolean(onTurnStagePolicy && options?.adaptive_context === true);

    try {
      controller.signal.throwIfAborted();
      const response = await this.fetchImpl(`${this.baseUrl}/dialogue/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/x-ndjson", ...expectedProviderHeader(options) },
        body: this.dialogueBody(message, sessionId, responseStyle, {
          ...options,
          ...(onSpeechCadence ? { speech_cadence: true } : {}),
          ...(supportsRate ? { speech_rate_adaptation: true } : {}),
          ...(supportsStagePolicy ? { stage_policy_stream: true } : {}),
        }),
        signal: controller.signal,
      });
      globalThis.clearTimeout(connectTimer);
      controller.signal.throwIfAborted();
      if (!response.ok) {
        const payload: unknown = await response.json().catch(() => null);
        controller.signal.throwIfAborted();
        throw createApiError(response.status, payload);
      }
      const currentTiming = parseDialogueTimingHeader(response.headers.get("X-Adaptive-Dialogue-Timing"));
      if (currentTiming) {
        // A restart may change the configured limit without changing provider.
        // Use the current server's offer, measured from send (not from the headers).
        timing = currentTiming;
        globalThis.clearTimeout(totalTimer);
        const remaining = totalMs() - (performance.now() - startedAt);
        if (remaining <= 0) totalTimeout();
        else totalTimer = globalThis.setTimeout(totalTimeout, remaining);
        controller.signal.throwIfAborted();
      }
      if (!response.body) {
        throw new DialogueApiError("BackendがStreaming応答を開始できませんでした。", 502, "stream_unavailable");
      }

      reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let started = false;
      let textStarted = false;
      let cadenceReceived = false;
      let policyReceived = false;
      let completed: DialogueResponse | null = null;
      const acceptEvent = (event: DialogueStreamEvent | null): void => {
        controller.signal.throwIfAborted();
        if (!event) return;
        if (event.type === "start") {
          if (started || completed) throw invalidStreamError();
          started = true;
          return;
        }
        if (!started || completed) throw invalidStreamError();
        if (event.type === "turn_pacing") {
          if (!textStarted && !cadenceReceived) {
            cadenceReceived = true;
            if (event.rateAdjustment && supportsRate) onSpeechCadence?.(event.gap_ms, event.rateAdjustment);
            else if (event.gap_ms > 0) onSpeechCadence?.(event.gap_ms);
          }
          return;
        }
        if (event.type === "turn_stage_policy") {
          if (!textStarted && !policyReceived && supportsStagePolicy) {
            policyReceived = true;
            onTurnStagePolicy?.(event.policy);
          }
          return;
        }
        if (event.type === "text_delta") {
          if (event.delta.trim()) {
            // A receipt, stage cue, raw bytes or whitespace don't show that the
            // model is making progress. Before first text, allow the full cold budget.
            if (progressTimer !== undefined) globalThis.clearTimeout(progressTimer);
            progressTimer = globalThis.setTimeout(
              () => timeOut("応答の受信が途中で止まりました。"), timing.idle_ms,
            );
          }
          textStarted = true;
          onTextDelta(event.delta);
        }
        if (event.type === "stage_cue") onStageCue?.(event);
        if (event.type === "complete") completed = event.response;
      };
      while (true) {
        const chunk = await reader.read();
        ended = chunk.done;
        controller.signal.throwIfAborted();
        buffer += decoder.decode(chunk.value, { stream: !chunk.done });
        if (buffer.length > 64_000) {
          throw new DialogueApiError("BackendのStreaming応答が上限を超えました。", 502, "stream_too_large");
        }
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const line of lines) {
          acceptEvent(parseDialogueStreamEvent(line));
        }
        if (chunk.done || completed) break;
      }
      acceptEvent(parseDialogueStreamEvent(buffer));
      if (!completed) {
        throw new DialogueApiError(
          "BackendのStreaming応答が完了する前に終了しました。",
          502,
          "incomplete_stream",
        );
      }
      return validateDialogueExtras(completed);
    } catch (error: unknown) {
      if (signal?.aborted) throw error;
      if (controller.signal.reason instanceof DialogueApiError) throw controller.signal.reason;
      if (error instanceof DialogueApiError) throw error;
      throw new DialogueApiError("Backendへ接続できませんでした。起動状態を確認してください。", null, "backend_connection_lost");
    } finally {
      globalThis.clearTimeout(totalTimer);
      globalThis.clearTimeout(connectTimer);
      if (progressTimer !== undefined) globalThis.clearTimeout(progressTimer);
      signal?.removeEventListener("abort", abortFromParent);
      if (reader) {
        if (!ended) void reader.cancel().catch(() => undefined);
        reader.releaseLock();
      }
    }
  }

  public async resetSession(sessionId: string, signal?: AbortSignal): Promise<SessionResetResponse> {
    const payload = await this.request(
      `/dialogue/sessions/${encodeURIComponent(sessionId)}`,
      { method: "DELETE" },
      signal,
      5_000,
    );
    if (!isSessionResetResponse(payload)) {
      throw new DialogueApiError("Backendから不正な会話リセット情報が返りました。");
    }
    return payload;
  }

  public async cancelActiveDialogue(sessionId: string): Promise<DialogueCancellationResponse> {
    const payload = await this.request(
      `/dialogue/sessions/${encodeURIComponent(sessionId)}/active`,
      { method: "DELETE" },
      undefined,
      5_000,
    );
    if (!isDialogueCancellationResponse(payload)) {
      throw new DialogueApiError("Backendから不正な応答停止情報が返りました。");
    }
    return payload;
  }

  public async listMemories(signal?: AbortSignal): Promise<PersistentMemoryListResponse> {
    const payload = await this.request("/memories", { method: "GET" }, signal, 5_000);
    if (!isPersistentMemoryListResponse(payload)) {
      throw new DialogueApiError("Backendから不正な長期記憶一覧が返りました。");
    }
    return payload;
  }

  public async createMemory(
    content: string,
    signal?: AbortSignal,
    options?: MemoryWriteOptions,
  ): Promise<PersistentMemoryMutationResponse> {
    return this.mutateMemory("/memories", "POST", content, signal, options);
  }

  public async createSharedDecision(
    draft: SharedDecisionDraft, signal?: AbortSignal,
  ): Promise<PersistentMemoryMutationResponse> {
    const { topic, choice, reason } = draft;
    const payload = await this.request("/memories/shared-decision", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ topic, choice, reason, approved: true }),
    }, signal, 5_000);
    if (!isPersistentMemoryMutationResponse(payload)) {
      throw new DialogueApiError("Backendから不正な記憶情報が返りました。");
    }
    return payload;
  }

  public async updateMemory(
    memoryId: string,
    content: string,
    signal?: AbortSignal,
    options?: MemoryWriteOptions,
  ): Promise<PersistentMemoryMutationResponse> {
    return this.mutateMemory(`/memories/${encodeURIComponent(memoryId)}`, "PATCH", content, signal, options);
  }

  public async deleteMemory(
    memoryId: string, signal?: AbortSignal, expectedRevision?: number,
  ): Promise<PersistentMemoryDeleteResponse> {
    const version = expectedRevision === undefined ? "" : `?expected_revision=${expectedRevision}`;
    const payload = await this.request(
      `/memories/${encodeURIComponent(memoryId)}${version}`,
      { method: "DELETE" },
      signal,
      5_000,
    );
    if (!isPersistentMemoryDeleteResponse(payload)) {
      throw new DialogueApiError("Backendから不正な長期記憶削除情報が返りました。");
    }
    return payload;
  }

  public async clearMemories(signal?: AbortSignal): Promise<PersistentMemoryClearResponse> {
    const payload = await this.request("/memories", { method: "DELETE" }, signal, 5_000);
    if (!isPersistentMemoryClearResponse(payload)) {
      throw new DialogueApiError("Backendから不正な長期記憶全削除情報が返りました。");
    }
    return payload;
  }

  private async mutateMemory(
    path: string,
    method: "POST" | "PATCH",
    content: string,
    signal?: AbortSignal,
    options?: MemoryWriteOptions,
  ): Promise<PersistentMemoryMutationResponse> {
    const payload = await this.request(
      path,
      {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...options, content }),
      },
      signal,
      5_000,
    );
    if (!isPersistentMemoryMutationResponse(payload)) {
      throw new DialogueApiError("Backendから不正な長期記憶更新情報が返りました。");
    }
    return payload;
  }

  private dialogueBody(
    message: string,
    sessionId: string,
    responseStyle: ResponseStyle,
    options?: DialogueOptions,
  ): string {
    const body = { ...options };
    delete body.expected_provider;
    return JSON.stringify({ ...body, message, session_id: sessionId, response_style: responseStyle });
  }

  private async request(
    path: string,
    init: RequestInit,
    parentSignal: AbortSignal | undefined,
    timeoutMs: number,
  ): Promise<unknown> {
    const controller = new AbortController();
    const abortFromParent = (): void => controller.abort(parentSignal?.reason);
    if (parentSignal?.aborted) abortFromParent();
    else parentSignal?.addEventListener("abort", abortFromParent, { once: true });
    const timeout = globalThis.setTimeout(() => controller.abort(new Error("timeout")), timeoutMs);

    try {
      controller.signal.throwIfAborted();
      const response = await this.fetchImpl(`${this.baseUrl}${path}`, { ...init, signal: controller.signal });
      const payload: unknown = await response.json().catch(() => null);
      controller.signal.throwIfAborted();
      if (!response.ok) throw createApiError(response.status, payload);
      return payload;
    } catch (error: unknown) {
      if (error instanceof DialogueApiError) throw error;
      if (controller.signal.aborted && !parentSignal?.aborted) {
        throw new DialogueApiError("Backendの応答が時間内に返りませんでした。", 504, "client_timeout");
      }
      if (parentSignal?.aborted) throw error;
      throw new DialogueApiError("Backendへ接続できませんでした。起動状態を確認してください。", null, "backend_connection_lost");
    } finally {
      globalThis.clearTimeout(timeout);
      parentSignal?.removeEventListener("abort", abortFromParent);
    }
  }
}

function createApiError(status: number, payload: unknown): DialogueApiError {
  if (isRecord(payload) && isRecord(payload["detail"])) {
    const detail = payload["detail"];
    return new DialogueApiError(
      typeof detail["message"] === "string" ? detail["message"] : "Backendでエラーが発生しました。",
      status,
      typeof detail["code"] === "string" ? detail["code"] : null,
      typeof detail["request_id"] === "string" ? detail["request_id"] : null,
    );
  }
  if (status >= 500) {
    return new DialogueApiError(
      "Backendで処理を完了できませんでした。起動状態を確認して、もう一度送信してください。",
      status,
      "backend_unavailable",
    );
  }
  return new DialogueApiError(
    "Backendがリクエストを処理できませんでした。画面を再読み込みして、もう一度試してください。",
    status,
    "request_failed",
  );
}

function isDialogueHealth(value: unknown): value is DialogueHealth {
  return (
    isRecord(value) &&
    (value["status"] === "ready" || value["status"] === "configuration_error") &&
    isProviderName(value["provider"]) &&
    typeof value["model"] === "string" &&
    typeof value["api_key_configured"] === "boolean" &&
    typeof value["message"] === "string" &&
    typeof value["session_memory_enabled"] === "boolean" &&
    typeof value["session_memory_max_turns"] === "number" &&
    typeof value["session_summary_enabled"] === "boolean" &&
    typeof value["emotional_continuity_enabled"] === "boolean" &&
    Number.isInteger(value["emotional_continuity_max_carry_turns"]) &&
    isNumberInRange(value["emotional_continuity_max_carry_turns"], 0, 10) &&
    typeof value["persistent_memory_enabled"] === "boolean" &&
    typeof value["persistent_memory_count"] === "number" &&
    isCharacterProfile(value["character"])
  );
}

function parseDialogueTiming(value: unknown): DialogueTiming | undefined {
  if (!isRecord(value)) return undefined;
  const { total_ms: total, idle_ms: idle } = value;
  return isNumberInRange(total, 1_000, 270_000) && Number.isInteger(total)
    && isNumberInRange(idle, 1_000, Math.min(total, 45_000)) && Number.isInteger(idle)
    ? { total_ms: total, idle_ms: idle } : undefined;
}

function parseDialogueTimingHeader(value: string | null): DialogueTiming | undefined {
  const parts = value?.match(/^([0-9]{1,6}),([0-9]{1,6})$/u);
  return parts ? parseDialogueTiming({ total_ms: Number(parts[1]), idle_ms: Number(parts[2]) }) : undefined;
}

function isCharacterProfile(value: unknown): value is CharacterProfile {
  if (!isRecord(value) || !isRecord(value["voice"]) || !isRecord(value["performance"])) return false;
  const voice = value["voice"];
  const performance = value["performance"];
  const colors = value["theme_colors"];
  return (
    typeof value["id"] === "string" && /^[a-z0-9_]{3,64}$/.test(value["id"]) &&
    typeof value["version"] === "string" && /^\d+\.\d+\.\d+$/.test(value["version"]) &&
    isNonemptyString(value["display_name"]) &&
    isNonemptyString(value["short_name"]) &&
    isNonemptyString(value["tagline"]) &&
    isNonemptyString(value["self_reference"]) &&
    isNonemptyString(value["user_reference"]) &&
    isStringArray(value["speech_principles"]) &&
    isStringArray(value["values"]) &&
    isStringArray(value["avoided_expressions"]) &&
    Array.isArray(colors) &&
    colors.length === 3 &&
    colors.every((color) => typeof color === "string" && /^#[0-9a-f]{6}$/i.test(color)) &&
    voice["provider"] === "voicevox" &&
    isNumberInRange(voice["speaker_id"], 0, 100_000) &&
    Number.isInteger(voice["speaker_id"]) &&
    isNumberInRange(voice["speed_scale"], 0.5, 2) &&
    isNumberInRange(voice["pitch_scale"], -0.15, 0.15) &&
    isNumberInRange(voice["intonation_scale"], 0, 2) &&
    isNumberInRange(performance["maximum_intensity"], 0.2, 1) &&
    isNumberInRange(performance["cue_intensity_scale"], 0, 1) &&
    isVoiceStyle(performance["default_voice_style"])
  );
}

function isStringArray(value: unknown): value is readonly string[] {
  return Array.isArray(value) && value.length > 0 && value.every(isNonemptyString);
}

function isNonemptyString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function isNumberInRange(value: unknown, minimum: number, maximum: number): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= minimum && value <= maximum;
}

function isVoiceStyle(value: unknown): value is CharacterProfile["performance"]["default_voice_style"] {
  return ["neutral", "warm", "bright", "gentle", "serious"].some((style) => style === value);
}

function isDialogueResponse(value: unknown): value is DialogueResponse {
  return (
    isRecord(value) &&
    typeof value["reply"] === "string" &&
    isResponseStyle(value["response_style"]) &&
    isPerformancePlan(value["performance"]) &&
    isEmotionalContinuity(value["continuity"]) &&
    isProviderName(value["provider"]) &&
    typeof value["model"] === "string" &&
    typeof value["request_id"] === "string" &&
    typeof value["latency_ms"] === "number" &&
    typeof value["first_text_ms"] === "number" &&
    typeof value["text_complete_ms"] === "number" &&
    typeof value["session_id"] === "string" &&
    typeof value["memory_turns"] === "number" &&
    typeof value["memory_max_turns"] === "number" &&
    typeof value["session_summary_available"] === "boolean" &&
    typeof value["relevant_memory_count"] === "number" &&
    (value["saved_memory"] === null || isPersistentMemoryItem(value["saved_memory"])) &&
    (value["learning_notice"] == null ||
      typeof value["learning_notice"] === "string" && value["learning_notice"].length <= 500)
  );
}

function validateDialogueExtras(response: DialogueResponse): DialogueResponse {
  const verified = { ...response };
  // Optional diagnostics must not discard an otherwise valid completed reply.
  if (verified.memory_candidate != null && !isMemoryCandidate(verified.memory_candidate)) {
    verified.memory_candidate = null;
  }
  if (verified.ai_context != null && !isAIContextTrace(verified.ai_context)) verified.ai_context = null;
  if (verified.stage_direction != null) verified.stage_direction = parseStageDirection(verified.stage_direction);
  if ("reflection_ready" in verified && typeof verified.reflection_ready !== "boolean") delete verified.reflection_ready;
  if ("experience_ready" in verified && typeof verified.experience_ready !== "boolean") delete verified.experience_ready;
  if ("proactive" in verified) verified.proactive = parseProactiveUpdate(verified.proactive);
  return verified;
}

function isMemoryCandidate(value: unknown): value is MemoryCandidate {
  return isRecord(value) &&
    typeof value["content"] === "string" &&
    value["content"].length > 0 && value["content"].length <= 500 &&
    MEMORY_KINDS.some((kind) => value["kind"] === kind) &&
    MEMORY_FACETS.some((facet) => value["facet"] === facet) &&
    typeof value["duplicate"] === "boolean" &&
    Array.isArray(value["conflicts"]) &&
    value["conflicts"].length <= 8 &&
    value["conflicts"].every((conflict: unknown) =>
      isRecord(conflict) && isMemoryReference(conflict) &&
      typeof conflict["content"] === "string" && conflict["content"].length <= 500 &&
      isRevision(conflict["revision"]),
    );
}

function isAIContextTrace(value: unknown): value is AIContextTrace {
  return isRecord(value) &&
    DIALOGUE_PURPOSES.some((purpose) => value["purpose"] === purpose) &&
    isResponseStyle(value["effective_style"]) &&
    ["off", "lexical", "hybrid"].some((mode) => value["retrieval"] === mode) &&
    isContextMemoryReferences(value["memory_refs"]) &&
    (value["retrieved_memory_refs"] === undefined || isContextMemoryReferences(value["retrieved_memory_refs"])) &&
    (value["retrieval_selection"] == null ||
      ["selected", "no_candidate", "missing_evidence", "general_question", "ambiguous"].includes(value["retrieval_selection"] as string)) &&
    (value["retrieval_planner_calls"] === undefined ||
      (Number.isInteger(value["retrieval_planner_calls"]) && isNumberInRange(value["retrieval_planner_calls"], 0, 1))) &&
    isRecord(value["tools"]) &&
    typeof value["tools"]["status"] === "string" && value["tools"]["status"].length <= 80 &&
    Number.isInteger(value["tools"]["calls"]) && isNumberInRange(value["tools"]["calls"], 0, 10) &&
    (value["model_run"] == null || isModelRun(value["model_run"])) &&
    Number.isInteger(value["input_chars"]) && isNumberInRange(value["input_chars"], 0, Number.MAX_SAFE_INTEGER);
}

function isContextMemoryReferences(value: unknown): boolean {
  return Array.isArray(value) && value.length <= 10 && value.every((reference: unknown) =>
    isRecord(reference) && isMemoryReference(reference) &&
    isNumberInRange(reference["score"], 0, Number.MAX_SAFE_INTEGER) &&
    typeof reference["method"] === "string" && reference["method"].length <= 80,
  );
}

function isModelRun(value: unknown): boolean {
  return isRecord(value) && typeof value["model"] === "string" && value["model"].length <= 120 &&
    isNumberInRange(value["calls"], 0, 20) && isNumberInRange(value["elapsed_ms"], 0, 600_000) &&
    (value["estimated_usd"] === null || isNumberInRange(value["estimated_usd"], 0, 100)) &&
    ["input_tokens", "output_tokens"].every((field) => value[field] === null ||
      (isNumberInRange(value[field], 0, Number.MAX_SAFE_INTEGER) && Number.isInteger(value[field])));
}

function isMemoryReference(value: Record<string, unknown>): boolean {
  return typeof value["id"] === "string" && /^[a-f0-9]{32}$/.test(value["id"]);
}

function isRevision(value: unknown): boolean {
  return Number.isInteger(value) && isNumberInRange(value, 1, Number.MAX_SAFE_INTEGER);
}

function isEmotionalContinuity(value: unknown): boolean {
  return (
    isRecord(value) &&
    ["neutral", "happy", "gentle", "curious", "cautious", "confused"].includes(String(value["emotion"])) &&
    isNumberInRange(value["intensity"], 0, 1) &&
    Number.isInteger(value["turn_index"]) &&
    isNumberInRange(value["turn_index"], 1, Number.MAX_SAFE_INTEGER) &&
    Number.isInteger(value["turns_held"]) &&
    isNumberInRange(value["turns_held"], 1, Number.MAX_SAFE_INTEGER) &&
    typeof value["carried_from_previous"] === "boolean" &&
    ["responsive", "engaged", "soft", "curious", "steady", "searching"].includes(String(value["gaze_behavior"])) &&
    isNumberInRange(value["motion_scale"], 0.4, 1.2) &&
    Number.isInteger(value["gesture_budget"]) &&
    isNumberInRange(value["gesture_budget"], 0, 3)
  );
}

function parseDialogueStreamEvent(line: string): DialogueStreamEvent | null {
  const normalized = line.trim();
  if (!normalized) return null;
  let value: unknown;
  try {
    value = JSON.parse(normalized);
  } catch {
    throw new DialogueApiError("Backendから不正なStreaming応答が返りました。", 502, "invalid_stream");
  }
  if (!isRecord(value) || typeof value["type"] !== "string") {
    throw new DialogueApiError("Backendから不正なStreaming応答が返りました。", 502, "invalid_stream");
  }
  if (value["type"] === "error" && isRecord(value["error"])) {
    const error = value["error"];
    throw new DialogueApiError(
      typeof error["message"] === "string" ? error["message"] : "Backendでエラーが発生しました。",
      null,
      typeof error["code"] === "string" ? error["code"] : "stream_failed",
      typeof error["request_id"] === "string" ? error["request_id"] : null,
    );
  }
  if (
    value["type"] === "start" &&
    typeof value["request_id"] === "string" &&
    isProviderName(value["provider"]) &&
    typeof value["model"] === "string"
  ) {
    return value as unknown as DialogueStreamEvent;
  }
  if (
    value["type"] === "text_delta" &&
    typeof value["delta"] === "string" &&
    typeof value["elapsed_ms"] === "number"
  ) {
    return value as unknown as DialogueStreamEvent;
  }
  if (value["type"] === "complete" && isDialogueResponse(value["response"])) {
    return value as unknown as DialogueStreamEvent;
  }
  if (value["type"] === "turn_pacing") {
    const gap = value["gap_ms"];
    const rateAdjustment = parseSpeechRateAdjustment(value["speed_percent"], value["speed_source"]);
    if ((!isSpeechGapMs(gap) && !(gap === 0 && rateAdjustment)) ||
      (!rateAdjustment && (value["speed_percent"] !== undefined || value["speed_source"] !== undefined))) return null;
    return typeof gap === "number" ? { type: "turn_pacing", gap_ms: gap, ...(rateAdjustment ? { rateAdjustment } : {}) } : null;
  }
  if (value["type"] === "turn_stage_policy") {
    const policy = parseAdaptivePolicy(value["policy"]);
    return policy ? { type: "turn_stage_policy", policy } : null;
  }
  if (value["type"] === "stage_cue") return parseSpeechStageCue(value);
  throw new DialogueApiError("Backendから不正なStreaming応答が返りました。", 502, "invalid_stream");
}

function invalidStreamError(): DialogueApiError {
  return new DialogueApiError("Backendから不正なStreaming応答順序が返りました。", 502, "invalid_stream");
}

function isDialogueCancellationResponse(value: unknown): value is DialogueCancellationResponse {
  return (
    isRecord(value) &&
    typeof value["session_id"] === "string" &&
    typeof value["cancelled"] === "boolean"
  );
}

function isAutomaticEvidence(value: unknown): boolean {
  if (value == null) return true;
  if (!isRecord(value) || typeof value["origin"] !== "string" || !Array.isArray(value["signals"])) return false;
  // Owner edits invalidate quotations, but retain the visual boundary for future use.
  if (value["origin"] === "owner_edit_protected") {
    return value["decision_provenance"] === "local_visual_grounded" && value["signals"].length === 0;
  }
  return value["signals"].length >= 1 && value["signals"].length <= 3
    && value["signals"].every((signal: unknown) => isRecord(signal)
      && typeof signal["quote"] === "string" && signal["quote"].length > 0 && signal["quote"].length <= 180
      && typeof signal["recorded_at"] === "string" && Number.isFinite(Date.parse(signal["recorded_at"])));
}

function isPersistentMemoryItem(value: unknown): value is PersistentMemoryItem {
  return (
    isRecord(value) &&
    typeof value["id"] === "string" &&
    typeof value["content"] === "string" &&
    (value["source"] === "manual" || value["source"] === "explicit") &&
    typeof value["created_at"] === "string" &&
    typeof value["updated_at"] === "string" &&
    typeof value["use_count"] === "number" &&
    (value["kind"] === undefined || MEMORY_KINDS.some((kind) => value["kind"] === kind)) &&
    (value["facet"] === undefined || MEMORY_FACETS.some((facet) => value["facet"] === facet)) &&
    (value["enabled"] === undefined || typeof value["enabled"] === "boolean") &&
    (value["revision"] === undefined || isRevision(value["revision"])) &&
    isAutomaticEvidence(value["automatic_evidence"])
  );
}

function isPersistentMemoryListResponse(value: unknown): value is PersistentMemoryListResponse {
  return (
    isRecord(value) &&
    Array.isArray(value["items"]) &&
    value["items"].every(isPersistentMemoryItem) &&
    typeof value["total"] === "number"
  );
}

function isPersistentMemoryMutationResponse(value: unknown): value is PersistentMemoryMutationResponse {
  return isRecord(value) && isPersistentMemoryItem(value["item"]) && typeof value["created"] === "boolean";
}

function isPersistentMemoryDeleteResponse(value: unknown): value is PersistentMemoryDeleteResponse {
  return isRecord(value) && typeof value["id"] === "string" && typeof value["deleted"] === "boolean";
}

function isPersistentMemoryClearResponse(value: unknown): value is PersistentMemoryClearResponse {
  return isRecord(value) && typeof value["deleted_count"] === "number";
}

function isSessionResetResponse(value: unknown): value is SessionResetResponse {
  return (
    isRecord(value) &&
    typeof value["session_id"] === "string" &&
    typeof value["cleared_turns"] === "number" &&
    typeof value["cleared_emotional_state"] === "boolean"
  );
}

function isProviderName(value: unknown): value is DialogueProviderName {
  return value === "mock" || value === "ollama" || value === "openai";
}

function expectedProviderHeader(options?: DialogueOptions): Record<string, string> {
  return options?.expected_provider ? { "X-Adaptive-Expected-Provider": options.expected_provider } : {};
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function parseLearningConsents(value: unknown): LearningConsents {
  const isConsent = (grant: unknown): grant is LearningConsents["memory"] =>
    isRecord(grant) && typeof grant["allowed"] === "boolean" && typeof grant["available"] === "boolean"
    && (!grant["allowed"] || grant["available"]) && typeof grant["revision"] === "string"
    && /^[a-f0-9]{32}$/u.test(grant["revision"]);
  if (!isRecord(value) || !isConsent(value["memory"]) || !isConsent(value["adaptation"])) {
    throw new DialogueApiError("学習に使う外部送信の許可を確認できませんでした。");
  }
  const shared = value["shared_experience_dialogue"];
  return { memory: value["memory"], adaptation: value["adaptation"],
    ...(isConsent(shared) ? { shared_experience_dialogue: shared } : {}) };
}
