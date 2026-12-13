import { describe, expect, it, vi } from "vitest";

import { DialogueApiError, DialogueClient } from "./DialogueClient";
import {
  DialogueController,
  type DialogueCallbacks,
  type DialogueGateway,
  type SpeechOutput,
} from "./DialogueController";
import type { PerformancePlan } from "../types/character";
import type {
  DialogueHealth,
  DialogueResponse,
  DialogueRole,
  EmotionalContinuity,
  PersistentMemoryItem,
} from "./types";

const READY_HEALTH: DialogueHealth = {
  status: "ready",
  provider: "mock",
  model: "mock-v1",
  api_key_configured: false,
  message: "ready",
  session_memory_enabled: true,
  session_memory_max_turns: 10,
  session_summary_enabled: true,
  emotional_continuity_enabled: true,
  emotional_continuity_max_carry_turns: 2,
  persistent_memory_enabled: true,
  persistent_memory_count: 0,
  character: {
    id: "tsukishiro_shizuku",
    version: "1.0.0",
    display_name: "月白 しずく",
    short_name: "しずく",
    tagline: "静かに寄り添い、考えをほどく案内役",
    self_reference: "わたし",
    user_reference: "あなた",
    speech_principles: ["穏やかに話す"],
    values: ["利用者の選択を尊重する"],
    avoided_expressions: ["過度な持ち上げ"],
    theme_colors: ["#202a5a", "#f7f8ff", "#8f82c7"],
    voice: {
      provider: "voicevox",
      speaker_id: 14,
      speed_scale: 0.96,
      pitch_scale: -0.01,
      intonation_scale: 0.94,
    },
    performance: {
      maximum_intensity: 0.72,
      cue_intensity_scale: 0.82,
      default_voice_style: "warm",
    },
  },
};

const MEMORY_ITEM: PersistentMemoryItem = {
  id: "a".repeat(32),
  content: "好きな色は青",
  source: "manual",
  created_at: "2026-08-17T00:00:00+00:00",
  updated_at: "2026-08-17T00:00:00+00:00",
  use_count: 0,
};

const PROPOSED_MEMORY = {
  content: "私は短い説明が好きです",
  kind: "semantic",
  facet: "preference",
  conflicts: [],
  duplicate: false,
} as const;

const MEMORY_GATEWAY = {
  cancelActiveDialogue: async (sessionId: string) => ({ session_id: sessionId, cancelled: true }),
  listMemories: async () => ({ items: [], total: 0 }),
  createMemory: async (content: string) => ({ item: { ...MEMORY_ITEM, content }, created: true }),
  createSharedDecision: async () => ({ item: MEMORY_ITEM, created: true }),
  updateMemory: async (_memoryId: string, content: string) => ({
    item: { ...MEMORY_ITEM, content },
    created: false,
  }),
  deleteMemory: async (memoryId: string) => ({ id: memoryId, deleted: true }),
  clearMemories: async () => ({ deleted_count: 0 }),
} satisfies Pick<
  DialogueGateway,
  | "cancelActiveDialogue"
  | "listMemories"
  | "createMemory"
  | "createSharedDecision"
  | "updateMemory"
  | "deleteMemory"
  | "clearMemories"
>;

const RESPONSE: DialogueResponse = {
  reply: "こんにちは。",
  response_style: "balanced",
  performance: {
    emotion: "neutral",
    intensity: 0.35,
    gesture: "small_nod",
    voice_style: "neutral",
    cues: [],
  },
  continuity: {
    emotion: "neutral",
    intensity: 0.35,
    turn_index: 1,
    turns_held: 1,
    carried_from_previous: false,
    gaze_behavior: "responsive",
    motion_scale: 0.876,
    gesture_budget: 1,
  },
  provider: "mock",
  model: "mock-v1",
  request_id: "request-1",
  latency_ms: 2,
  first_text_ms: 1,
  text_complete_ms: 2,
  session_id: "session-test-alpha",
  memory_turns: 1,
  memory_max_turns: 10,
  session_summary_available: false,
  relevant_memory_count: 0,
  saved_memory: null,
};

function createCallbacks() {
  const messages: Array<[DialogueRole, string]> = [];
  const states: string[] = [];
  const busy: boolean[] = [];
  const errors: string[] = [];
  const connections: Array<DialogueHealth | null> = [];
  const latencies: number[] = [];
  const partialAssistantMessages: string[] = [];
  const completedAssistantMessages: string[] = [];
  const responseTimings: Array<[string, number]> = [];
  const memories: Array<[number, number]> = [];
  const persistentMemories: Array<readonly PersistentMemoryItem[]> = [];
  const memoryNotices: string[] = [];
  const memoryBusy: boolean[] = [];
  const performances: PerformancePlan[] = [];
  const continuities: EmotionalContinuity[] = [];
  let conversationResets = 0;
  let cancellations = 0;
  let partialDiscards = 0;
  const callbacks: DialogueCallbacks = {
    onConnectionChange: (health) => connections.push(health),
    onMessage: (role, text) => messages.push([role, text]),
    onPartialAssistantMessage: (text) => partialAssistantMessages.push(text),
    onCompleteAssistantMessage: (text) => {
      completedAssistantMessages.push(text);
      messages.push(["assistant", text]);
    },
    onDiscardPartialAssistantMessage: () => {
      partialDiscards += 1;
    },
    onBusyChange: (value) => busy.push(value),
    onCharacterState: (state) => states.push(state),
    onPerformancePlan: (performance) => performances.push(performance),
    onContinuityChange: (continuity) => continuities.push(continuity),
    onError: (message) => errors.push(message),
    onClearError: vi.fn(),
    onLatency: (latencyMs) => latencies.push(latencyMs),
    onResponseTiming: (stage, latencyMs) => responseTimings.push([stage, latencyMs]),
    onMemoryChange: (turns, maxTurns) => memories.push([turns, maxTurns]),
    onPersistentMemoriesChange: (items) => persistentMemories.push(items),
    onMemoryNotice: (message) => memoryNotices.push(message),
    onCancelled: () => {
      cancellations += 1;
    },
    onPersistentMemoryBusyChange: (value) => memoryBusy.push(value),
    onConversationReset: () => {
      conversationResets += 1;
    },
  };
  return {
    callbacks,
    messages,
    states,
    busy,
    errors,
    connections,
    latencies,
    partialAssistantMessages,
    completedAssistantMessages,
    responseTimings,
    memories,
    persistentMemories,
    memoryNotices,
    memoryBusy,
    performances,
    continuities,
    get conversationResets() {
      return conversationResets;
    },
    get cancellations() {
      return cancellations;
    },
    get partialDiscards() {
      return partialDiscards;
    },
  };
}

describe("dialogue stream deadlines", () => {
  const start = { type: "start", request_id: "request-1", provider: "ollama", model: "local-test" };
  const textDelta = (delta: string) => ({ type: "text_delta", delta, elapsed_ms: 0 });
  const complete = { type: "complete", response: RESPONSE };

  function streamCase(
    events: ReadonlyArray<readonly [milliseconds: number, event: unknown]>,
    health?: object,
    timingHeader?: string,
    headerDelayMs = 0,
  ) {
    const fetchMock = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
      if (String(url).endsWith("/health")) return Response.json(health ?? READY_HEALTH);
      if (headerDelayMs) await new Promise<void>(resolve => setTimeout(resolve, headerDelayMs));
      const encoder = new TextEncoder();
      let runs: ReturnType<typeof setTimeout>[] = [];
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          const abort = (): void => {
            for (const run of runs) clearTimeout(run);
            runs = [];
            controller.error(init?.signal?.reason);
          };
          if (init?.signal?.aborted) {
            abort();
            return;
          }
          init?.signal?.addEventListener("abort", abort, { once: true });
          runs = events.map(([milliseconds, event], position) => setTimeout(() => {
            controller.enqueue(encoder.encode(JSON.stringify(event) + "\n"));
            if (event === complete && position === events.length - 1) {
              init?.signal?.removeEventListener("abort", abort);
              controller.close();
            }
          }, milliseconds));
        },
        cancel() {
          for (const run of runs) clearTimeout(run);
        },
      });
      return new Response(stream, { headers: {
        "Content-Type": "application/x-ndjson",
        ...(timingHeader !== undefined ? { "X-Adaptive-Dialogue-Timing": timingHeader } : {}),
      } });
    });
    return new DialogueClient(fetchMock);
  }

  it("allows a cold Ollama turn to start after 35 seconds under the announced budget", async () => {
    vi.useFakeTimers();
    try {
      const client = streamCase([[0, start], [49_000, textDelta("一文目。")], [59_000, complete]], {
        ...READY_HEALTH, provider: "ollama",
        dialogue_timing: { total_ms: 90_000, idle_ms: 25_000 },
      });
      await client.getHealth();
      const onDelta = vi.fn();
      const done = client.streamMessage("続き", "session-test-alpha", "balanced", onDelta,
        undefined, { expected_provider: "ollama" }).catch((error: unknown) => error);
      await vi.advanceTimersByTimeAsync(59_000);
      await expect(done).resolves.toEqual(RESPONSE);
      expect(onDelta).toHaveBeenCalledWith("一文目。");
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps a healthy stream alive past 35 seconds even with an older health response", async () => {
    vi.useFakeTimers();
    try {
      const client = streamCase([[0, start], [14_000, textDelta("一文目。")],
        [28_000, textDelta("二文目。")], [42_000, textDelta("三文目。")], [45_000, complete]]);
      const onDelta = vi.fn();
      const done = client.streamMessage("続き", "session-test-alpha", "balanced", onDelta)
        .catch((error: unknown) => error);
      await vi.advanceTimersByTimeAsync(45_000);
      await expect(done).resolves.toEqual(RESPONSE);
      expect(onDelta).toHaveBeenCalledTimes(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it("uses a valid live stream budget instead of a stale cached budget for the same provider", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] });
    try {
      const client = streamCase([[0, start], [49_000, textDelta("一文目。")], [58_000, complete]], {
        ...READY_HEALTH, provider: "ollama",
        dialogue_timing: { total_ms: 28_000, idle_ms: 15_000 },
      }, "90000,30000", 2_000);
      await client.getHealth();
      const onDelta = vi.fn();
      const done = client.streamMessage("続き", "session-test-alpha", "balanced", onDelta,
        undefined, { expected_provider: "ollama" }).catch((error: unknown) => error);
      await vi.advanceTimersByTimeAsync(60_000);
      await expect(done).resolves.toEqual(RESPONSE);
      expect(onDelta).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps a finite first-text deadline if the timing header is invalid", async () => {
    vi.useFakeTimers();
    try {
      const client = streamCase([[0, start], [45_000, textDelta("遅れた応答。")]], {
        ...READY_HEALTH, provider: "ollama",
        dialogue_timing: { total_ms: 30_000, idle_ms: 15_000 },
      }, "999999,1000");
      await client.getHealth();
      const onDelta = vi.fn();
      const done = client.streamMessage("続き", "session-test-alpha", "balanced", onDelta)
        .catch((error: unknown) => error);
      await vi.advanceTimersByTimeAsync(35_000);
      await expect(done).resolves.toMatchObject({ code: "client_timeout" });
      expect(onDelta).not.toHaveBeenCalled();
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not extend the progress watchdog for whitespace-only events", async () => {
    vi.useFakeTimers();
    try {
      const client = streamCase([[0, start], [1_000, textDelta("一文目。")],
        [13_000, textDelta(" ")], [19_000, textDelta("\n")]], {
        ...READY_HEALTH, provider: "ollama",
        dialogue_timing: { total_ms: 90_000, idle_ms: 20_000 },
      });
      await client.getHealth();
      const done = client.streamMessage("続き", "session-test-alpha", "balanced", vi.fn())
        .catch((error: unknown) => error);
      await vi.advanceTimersByTimeAsync(21_000);
      await expect(done).resolves.toMatchObject({ code: "client_timeout", message: "応答の受信が途中で止まりました。" });
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("accepts actual stage cues without mistaking them for more dialogue text", async () => {
    vi.useFakeTimers();
    try {
      const cue = (segment_index: number, text: string) => ({
        type: "stage_cue", segment_index, text, direction: { intent: "empathy", intensity: 0.4 },
      });
      const client = streamCase([[0, start], [1_000, textDelta("一文目。二文目。")],
        [13_000, cue(0, "一文目。")], [19_000, cue(1, "二文目。")]], {
        ...READY_HEALTH, provider: "ollama",
        dialogue_timing: { total_ms: 90_000, idle_ms: 20_000 },
      });
      await client.getHealth();
      const onCue = vi.fn();
      const done = client.streamMessage("続き", "session-test-alpha", "balanced", vi.fn(),
        undefined, undefined, onCue).catch((error: unknown) => error);
      await vi.advanceTimersByTimeAsync(21_000);
      expect(onCue).toHaveBeenCalledTimes(2);
      await expect(done).resolves.toMatchObject({ code: "client_timeout", message: "応答の受信が途中で止まりました。" });
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("still enforces the whole-turn ceiling even with continual meaningful progress", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] });
    try {
      const client = streamCase([[0, start], [8_000, textDelta("一。")],
        [16_000, textDelta("二。")], [24_000, textDelta("三。")], [32_000, textDelta("四。")],
        [40_000, textDelta("五。")], [48_000, complete]], {
        ...READY_HEALTH, provider: "ollama",
        dialogue_timing: { total_ms: 90_000, idle_ms: 12_000 },
      }, "40000,12000", 2_000);
      await client.getHealth();
      const onDelta = vi.fn();
      const done = client.streamMessage("続き", "session-test-alpha", "balanced", onDelta)
        .catch((error: unknown) => error);
      await vi.advanceTimersByTimeAsync(45_000);
      await expect(done).resolves.toMatchObject({ code: "client_timeout", message: "応答を完了できる時間を超えました。" });
      expect(onDelta).toHaveBeenCalledTimes(5);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("bounds an unanswered fetch independently from a cold model after stream headers", async () => {
    vi.useFakeTimers();
    try {
      const client = new DialogueClient((_url, request) => new Promise((_resolve, reject) => {
        request?.signal?.addEventListener("abort", () => reject(request.signal?.reason), { once: true });
      }));
      const done = client.streamMessage("続き", "session-test-alpha", "balanced", vi.fn())
        .catch((error: unknown) => error);
      await vi.advanceTimersByTimeAsync(10_000);
      await expect(done).resolves.toMatchObject({ code: "client_timeout", message: "Backendとの通信を開始できませんでした。" });
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("gives explicit cancellation precedence and cleans up its progress and hard timers", async () => {
    vi.useFakeTimers();
    try {
      const client = streamCase([[0, start], [100, textDelta("一文目。")], [20_000, complete]]);
      const onDelta = vi.fn();
      const owner = new AbortController();
      const done = client.streamMessage("続き", "session-test-alpha", "balanced", onDelta, owner.signal)
        .catch((error: unknown) => error);
      await vi.advanceTimersByTimeAsync(100);
      owner.abort();
      await expect(done).resolves.toMatchObject({ name: "AbortError" });
      expect(onDelta).toHaveBeenCalledTimes(1);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });
});

it("validates the versioned character profile in backend health", async () => {
  const fetchMock = vi.fn(async () => new Response(JSON.stringify(READY_HEALTH), { status: 200 }));
  const client = new DialogueClient(fetchMock, "/api", 1000);

  await expect(client.getHealth()).resolves.toEqual(READY_HEALTH);
});

it("rejects an invalid character profile before it reaches the UI", async () => {
  const invalidHealth = {
    ...READY_HEALTH,
    character: { ...READY_HEALTH.character, theme_colors: ["not-a-color", "#ffffff", "#000000"] },
  };
  const fetchMock = vi.fn(async () => new Response(JSON.stringify(invalidHealth), { status: 200 }));
  const client = new DialogueClient(fetchMock, "/api", 1000);

  await expect(client.getHealth()).rejects.toBeInstanceOf(DialogueApiError);
});

it("validates and sends the latest text message to the backend", async () => {
  const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
    expect(init?.method).toBe("POST");
    expect(init?.body).toBe(
      JSON.stringify({ message: "テスト", session_id: "session-test-alpha", response_style: "detailed" }),
    );
    return new Response(JSON.stringify(RESPONSE), { status: 200 });
  });
  const client = new DialogueClient(fetchMock, "/api", 1000);

  await expect(client.sendMessage("テスト", "session-test-alpha", "detailed")).resolves.toEqual(RESPONSE);
});

it("uses identical opt-ins for JSON and streaming without putting proposals in speech deltas", async () => {
  const options = {
    use_persistent_memory: false, suggest_memory: true, adaptive_context: true, learning_tools: false,
  };
  const response = { ...RESPONSE, memory_candidate: PROPOSED_MEMORY };
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    expect(JSON.parse(String(init?.body))).toEqual({
      message: PROPOSED_MEMORY.content, session_id: "session-test-alpha", response_style: "balanced", ...options,
    });
    if (String(input).endsWith("/stream")) {
      return new Response([
        { type: "start", request_id: "request-1", provider: "mock", model: "mock-v1" },
        { type: "text_delta", delta: RESPONSE.reply, elapsed_ms: 1 },
        { type: "complete", response },
      ].map((event) => JSON.stringify(event)).join("\n"));
    }
    return new Response(JSON.stringify(response));
  });
  const client = new DialogueClient(fetchMock, "/api", 1000);
  const delta = vi.fn();
  await expect(client.sendMessage(PROPOSED_MEMORY.content, "session-test-alpha", "balanced", undefined, options))
    .resolves.toMatchObject({ memory_candidate: PROPOSED_MEMORY });
  await expect(client.streamMessage(PROPOSED_MEMORY.content, "session-test-alpha", "balanced", delta, undefined, options))
    .resolves.toMatchObject({ memory_candidate: PROPOSED_MEMORY });
  expect(delta).toHaveBeenCalledExactlyOnceWith(RESPONSE.reply);
});

it("drops malformed optional metadata without discarding an otherwise valid reply", async () => {
  const payload = {
    ...RESPONSE,
    memory_candidate: { ...PROPOSED_MEMORY, conflicts: [{ id: "not-a-memory-id", revision: 0, content: "old" }] },
    ai_context: { purpose: "fake" },
  };
  const client = new DialogueClient(async () => new Response(JSON.stringify(payload)), "/api", 1000);
  await expect(client.sendMessage("確認", "session-test-alpha", "balanced"))
    .resolves.toEqual({ ...RESPONSE, memory_candidate: null, ai_context: null });
});

it("rejects an unbounded emotional continuity response", async () => {
  const invalid = {
    ...RESPONSE,
    continuity: { ...RESPONSE.continuity, gaze_behavior: "arbitrary_bone_script" },
  };
  const client = new DialogueClient(
    vi.fn(async () => new Response(JSON.stringify(invalid), { status: 200 })),
    "/api",
    1000,
  );

  await expect(client.sendMessage("テスト", "session-test-alpha", "balanced")).rejects.toBeInstanceOf(
    DialogueApiError,
  );
});

it("parses chunked NDJSON and exposes only validated text deltas", async () => {
  const encoder = new TextEncoder();
  const payload = [
    { type: "start", request_id: "request-1", provider: "mock", model: "mock-v1" },
    { type: "text_delta", delta: "こん", elapsed_ms: 1 },
    { type: "text_delta", delta: "にちは。", elapsed_ms: 2 },
    { type: "complete", response: RESPONSE },
  ].map((event) => `${JSON.stringify(event)}\n`).join("");
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(encoder.encode(payload.slice(0, 41)));
      controller.enqueue(encoder.encode(payload.slice(41)));
      controller.close();
    },
  });
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    expect(String(input)).toBe("/api/dialogue/stream");
    return new Response(body, { status: 200, headers: { "Content-Type": "application/x-ndjson" } });
  });
  const deltas: string[] = [];
  const client = new DialogueClient(fetchMock, "/api", 1000);

  await expect(
    client.streamMessage("テスト", "session-test-alpha", "balanced", (delta) => deltas.push(delta)),
  ).resolves.toEqual(RESPONSE);
  expect(deltas).toHaveLength(2);
  expect(deltas.join("")).toBe("こんにちは。");
});

it.each([true, false])("negotiates early stage and speech rate without letting late events change a turn (%s)", async (enabled) => {
  const policy = {
    scene: "development", motion: "less", wave: "normal", frequency: "normal", expression: "normal",
    backchannel: "normal", gaze: "normal", detail: "normal", sources: { motion: "approved" }, memory_ids: ["private"],
  };
  const events = [
    { type: "start", request_id: "stream-rate", provider: "mock", model: "mock-v1" },
    { type: "turn_pacing", gap_ms: 0, speed_percent: 107, speed_source: "approved" },
    { type: "turn_stage_policy", policy: { ...policy, motion: ["less"] } },
    { type: "turn_pacing", gap_ms: 0, speed_percent: 92, speed_source: "approved" },
    { type: "turn_stage_policy", policy },
    { type: "text_delta", elapsed_ms: 1, delta: "最初の文。" },
    { type: "turn_pacing", gap_ms: 180, speed_percent: 108, speed_source: "current" },
    { type: "turn_stage_policy", policy: { ...policy, motion: "more" } },
    { type: "complete", response: RESPONSE },
  ];
  const fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
    const request = JSON.parse(String(init?.body));
    expect(request.speech_cadence).toBe(true);
    expect(request.stage_policy_stream).toBe(enabled ? true : undefined);
    expect(request.speech_rate_adaptation).toBe(enabled ? true : undefined);
    return new Response(events.map((event) => JSON.stringify(event)).join("\n"));
  });
  const called: string[] = [];
  const cadence = vi.fn(() => called.push("pacing"));
  const stage = vi.fn(() => called.push("stage"));
  await new DialogueClient(fetch).streamMessage("テスト", "session-test-alpha", "balanced", () => called.push("text"),
    undefined, { adaptive_context: enabled }, undefined, cadence, stage);
  expect(called).toEqual(enabled ? ["pacing", "stage", "text"] : ["text"]);
  if (enabled) {
    expect(cadence).toHaveBeenCalledExactlyOnceWith(0, { percent: 92, source: "approved" });
    expect(stage).toHaveBeenCalledExactlyOnceWith({ ...policy, memory_ids: undefined });
  }
});

it.each([true, false])("negotiates the rate for behavior learning without the legacy context toggle (%s)", async (memoryEnabled) => {
  const stream = [
    { type: "start", request_id: "rate-learning", provider: "mock", model: "mock-v1" },
    { type: "turn_pacing", gap_ms: 0, speed_percent: 92, speed_source: "approved" },
    { type: "text_delta", elapsed_ms: 1, delta: "最初の文。" },
    { type: "complete", response: RESPONSE },
  ].map(event => JSON.stringify(event)).join("\n");
  const fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
    const request = JSON.parse(String(init?.body));
    expect(request.speech_rate_adaptation).toBe(memoryEnabled ? true : undefined);
    expect(request.adaptive_context).not.toBe(true);
    return new Response(stream);
  });
  const cadence = vi.fn();
  await new DialogueClient(fetch).streamMessage("テスト", "session-test-alpha", "balanced", vi.fn(),
    undefined, { use_persistent_memory: memoryEnabled, auto_learn_behavior: true }, undefined, cadence);
  expect(cadence).toHaveBeenCalledTimes(memoryEnabled ? 1 : 0);
});

it("turns a typed stream error event into a safe actionable error", async () => {
  const fetchMock = vi.fn(async () =>
    new Response(
      `${JSON.stringify({
        type: "error",
        error: { code: "rate_limited", message: "少し待ってください。", request_id: "stream-req-1" },
      })}\n`,
      { status: 200, headers: { "Content-Type": "application/x-ndjson" } },
    ),
  );
  const client = new DialogueClient(fetchMock, "/api", 1000);

  await expect(
    client.streamMessage("テスト", "session-test-alpha", "balanced", vi.fn()),
  ).rejects.toMatchObject({
    message: "少し待ってください。",
    code: "rate_limited",
    requestId: "stream-req-1",
  });
});

it("resets one backend conversation session", async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    expect(String(input)).toBe("/api/dialogue/sessions/session-test-alpha");
    expect(init?.method).toBe("DELETE");
    return new Response(
      JSON.stringify({ session_id: "session-test-alpha", cleared_turns: 2, cleared_emotional_state: true }),
      { status: 200 },
    );
  });
  const client = new DialogueClient(fetchMock, "/api", 1000);

  await expect(client.resetSession("session-test-alpha")).resolves.toEqual({
    session_id: "session-test-alpha",
    cleared_turns: 2,
    cleared_emotional_state: true,
  });
});

it("requests cancellation for one active backend dialogue", async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    expect(String(input)).toContain("/dialogue/sessions/session-test-alpha/active");
    expect(init?.method).toBe("DELETE");
    return new Response(
      JSON.stringify({ session_id: "session-test-alpha", cancelled: true }),
      { status: 200 },
    );
  });
  const client = new DialogueClient(fetchMock, "/api", 1000);

  await expect(client.cancelActiveDialogue("session-test-alpha")).resolves.toEqual({
    session_id: "session-test-alpha",
    cancelled: true,
  });
});

it("validates persistent memory CRUD responses", async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path === "/api/memories" && init?.method === "GET") {
      return new Response(JSON.stringify({ items: [MEMORY_ITEM], total: 1 }), { status: 200 });
    }
    if (path === "/api/memories" && init?.method === "POST") {
      expect(init.body).toBe(JSON.stringify({ content: "好きな色は青" }));
      return new Response(JSON.stringify({ item: MEMORY_ITEM, created: true }), { status: 200 });
    }
    if (path.endsWith(MEMORY_ITEM.id) && init?.method === "PATCH") {
      return new Response(JSON.stringify({ item: { ...MEMORY_ITEM, content: "青が好き" }, created: false }), {
        status: 200,
      });
    }
    if (path === `/api/memories/${MEMORY_ITEM.id}?expected_revision=8` && init?.method === "DELETE") {
      return new Response(JSON.stringify({ id: MEMORY_ITEM.id, deleted: true }), { status: 200 });
    }
    return new Response(JSON.stringify({ deleted_count: 1 }), { status: 200 });
  });
  const client = new DialogueClient(fetchMock, "/api", 1000);

  await expect(client.listMemories()).resolves.toMatchObject({ total: 1 });
  await expect(client.createMemory("好きな色は青")).resolves.toMatchObject({ created: true });
  await expect(client.updateMemory(MEMORY_ITEM.id, "青が好き")).resolves.toMatchObject({ created: false });
  await expect(client.deleteMemory(MEMORY_ITEM.id, undefined, 8)).resolves.toMatchObject({ deleted: true });
  await expect(client.clearMemories()).resolves.toEqual({ deleted_count: 1 });
});

it("retains an owner-edited visual decision without accepting ungrounded automatic entries", async () => {
  const marker = { origin: "owner_edit_protected", signals: [], decision_provenance: "local_visual_grounded" };
  const item = { ...MEMORY_ITEM, automatic_evidence: marker };
  const client = new DialogueClient(async (_input, init) => Response.json(
    init?.method === "PATCH" ? { item, created: false } : { items: [item], total: 1 },
  ), "/api", 1000);
  await expect(client.updateMemory(item.id, item.content)).resolves.toMatchObject({ item });
  await expect(client.listMemories()).resolves.toMatchObject({ items: [item] });
  marker.decision_provenance = "consented_owner_text";
  await expect(client.listMemories()).rejects.toThrow();
  marker.origin = "owner_statement";
  await expect(client.listMemories()).rejects.toThrow();
});

it("submits only the explicitly approved shared decision text", async () => {
  const draft = { topic: "照明", choice: "青いランプ", reason: "夜の机に合う" };
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    expect(String(input)).toBe("/api/memories/shared-decision");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ ...draft, approved: true });
    return new Response(JSON.stringify({ item: MEMORY_ITEM, created: true }), { status: 200 });
  });
  const client = new DialogueClient(fetchMock, "/api", 1000);
  const draftWithExtra = { ...draft, pixels: "never send this", assistantGuess: "never send this" };
  await expect(client.createSharedDecision(draftWithExtra)).resolves.toMatchObject({ created: true });
});

it("revokes a retired owner-text learning scope without sending evidence or cancelling unrelated scopes", async () => {
  const target = "bce2a292-8cd8-4bb1-9ec7-c20ee9ad05c4";
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    expect(String(input)).toBe("/api/dialogue/sessions/session-test-alpha/semantic-memory?shared_learning_target=" + target);
    expect(init).toMatchObject({ method: "DELETE", keepalive: true });
    expect(init?.body).toBeUndefined();
    return new Response(null, { status: 204 });
  });
  const client = new DialogueClient(fetchMock, "/api", 1000);
  await expect(client.stopSemanticMemory("session-test-alpha", target)).resolves.toBeUndefined();
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("uses the backend public error instead of leaking an unknown payload", async () => {
  const fetchMock = vi.fn(async () =>
    new Response(
      JSON.stringify({ detail: { code: "rate_limited", message: "少し待ってください。", request_id: "req-1" } }),
      { status: 429 },
    ),
  );
  const client = new DialogueClient(fetchMock, "/api", 1000);

  await expect(client.sendMessage("テスト", "session-test-alpha", "balanced")).rejects.toMatchObject({
    message: "少し待ってください。",
    status: 429,
    code: "rate_limited",
    requestId: "req-1",
  });
});

it("turns an unstructured backend failure into actionable recovery guidance", async () => {
  const fetchMock = vi.fn(async () => new Response("proxy failure", { status: 500 }));
  const client = new DialogueClient(fetchMock, "/api", 1000);

  await expect(client.sendMessage("テスト", "session-test-alpha", "balanced")).rejects.toMatchObject({
    message: "Backendで処理を完了できませんでした。起動状態を確認して、もう一度送信してください。",
    status: 500,
    code: "backend_unavailable",
  });
});

describe("DialogueController", () => {
  it("retries transient startup health once without repeating a conversation or a configuration failure", async () => {
    vi.useFakeTimers();
    const sendMessage = vi.fn(async () => RESPONSE);
    const getHealth = vi.fn<DialogueGateway["getHealth"]>()
      .mockRejectedValueOnce(new DialogueApiError("Backend warming up", 504, "client_timeout"))
      .mockResolvedValueOnce(READY_HEALTH)
      .mockRejectedValueOnce(new DialogueApiError("invalid health"));
    const observed = createCallbacks();
    const controller = new DialogueController({
      ...MEMORY_GATEWAY,
      getHealth, sendMessage,
      resetSession: async (sessionId) => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
    }, observed.callbacks);
    try {
      const connection = controller.initialize();
      await vi.advanceTimersByTimeAsync(350);
      await connection;
      expect(observed.connections).toEqual([READY_HEALTH]);
      await controller.initialize();
      expect(getHealth).toHaveBeenCalledTimes(3);
      expect(observed.connections).toEqual([READY_HEALTH, null]);
      expect(sendMessage).not.toHaveBeenCalled();
    } finally {
      controller.dispose();
      vi.useRealTimers();
    }
  });

  it("does not offer a proposal if a late result arrives after cancellation", async () => {
    let finalize: (response: DialogueResponse) => void = () => {};
    const createMemory = vi.fn(MEMORY_GATEWAY.createMemory);
    const gateway: DialogueGateway = {
      ...MEMORY_GATEWAY,
      createMemory,
      getHealth: async () => READY_HEALTH,
      sendMessage: async () => new Promise((resolve) => { finalize = resolve; }),
      resetSession: async (sessionId) => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
    };
    const observed = createCallbacks();
    const candidateObserved = vi.fn();
    const controller = new DialogueController(gateway, { ...observed.callbacks, onMemoryCandidate: candidateObserved });
    await controller.initialize();
    controller.setDialogueOptions({ suggest_memory: true });
    expect(controller.send(PROPOSED_MEMORY.content)).toBe(true);
    expect(controller.cancelResponse()).toBe(true);
    finalize({ ...RESPONSE, memory_candidate: PROPOSED_MEMORY });
    await vi.waitFor(() => expect(observed.busy).toEqual([true, false]));
    expect(observed.cancellations).toBe(1);
    expect(candidateObserved).not.toHaveBeenCalled();
    expect(createMemory).not.toHaveBeenCalled();
    controller.dispose();
  });
  it("renders streamed text incrementally before final validation", async () => {
    const gateway: DialogueGateway = {
      ...MEMORY_GATEWAY,
      getHealth: async () => READY_HEALTH,
      sendMessage: async () => RESPONSE,
      streamMessage: async (_message, _sessionId, _responseStyle, onTextDelta) => {
        onTextDelta("こん");
        await Promise.resolve();
        onTextDelta("にちは。");
        return RESPONSE;
      },
      resetSession: async (sessionId) => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
    };
    const observed = createCallbacks();
    const controller = new DialogueController(gateway, observed.callbacks);

    await controller.initialize();
    expect(controller.send("テスト")).toBe(true);
    await vi.waitFor(() => expect(observed.busy.at(-1)).toBe(false));

    expect(observed.partialAssistantMessages).toHaveLength(2);
    expect(observed.partialAssistantMessages.at(-1)).toBe("こんにちは。");
    expect(observed.completedAssistantMessages).toHaveLength(1);
    expect(observed.completedAssistantMessages[0]).toBe("こんにちは。");
    expect(observed.responseTimings.map(([stage]) => stage)).toEqual(["first-text", "text-complete"]);
    controller.dispose();
  });

  it("feeds closed text toward streaming speech and finalizes it with the validated plan", async () => {
    const gateway: DialogueGateway = {
      ...MEMORY_GATEWAY,
      getHealth: async () => READY_HEALTH,
      sendMessage: async () => RESPONSE,
      streamMessage: async (_message, _sessionId, _responseStyle, onTextDelta) => {
        onTextDelta("こん");
        await Promise.resolve();
        onTextDelta("にちは。");
        return RESPONSE;
      },
      resetSession: async (sessionId) => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
    };
    let onSpeechStarted: (() => void) | undefined;
    const speech: SpeechOutput = {
      speak: vi.fn(),
      beginStreaming: vi.fn((onStarted) => {
        onSpeechStarted = onStarted;
      }),
      appendStreamingText: vi.fn((delta) => {
        if (delta === "にちは。") onSpeechStarted?.();
      }),
      completeStreaming: vi.fn(),
      toggle: vi.fn(),
      stop: vi.fn(),
      discard: vi.fn(),
      dispose: vi.fn(),
    };
    const observed = createCallbacks();
    const controller = new DialogueController(gateway, observed.callbacks, speech);

    await controller.initialize();
    expect(controller.send("テスト")).toBe(true);
    await vi.waitFor(() => expect(observed.busy.at(-1)).toBe(false));

    expect(speech.beginStreaming).toHaveBeenCalledOnce();
    expect(speech.appendStreamingText).toHaveBeenNthCalledWith(1, "こん");
    expect(speech.appendStreamingText).toHaveBeenNthCalledWith(2, "にちは。");
    expect(speech.completeStreaming).toHaveBeenCalledWith(RESPONSE.reply, RESPONSE.performance);
    expect(speech.speak).not.toHaveBeenCalled();
    expect(observed.responseTimings.map(([stage]) => stage)).toEqual([
      "first-text",
      "speech-start",
      "text-complete",
    ]);
    expect(observed.states).toContain("speaking");
    controller.dispose();
  });

  it("stops only the voice mid-turn without replaying partial text or cancelling the response", async () => {
    let finish!: () => void;
    const gate = new Promise<void>(resolve => { finish = resolve; });
    const cancelActiveDialogue = vi.fn();
    const gateway: DialogueGateway = {
      ...MEMORY_GATEWAY, getHealth: async () => READY_HEALTH, sendMessage: async () => RESPONSE,
      streamMessage: async (_message, _sessionId, _style, onTextDelta) => {
        onTextDelta("こん"); await gate; onTextDelta("にちは。"); return RESPONSE;
      },
      cancelActiveDialogue,
      resetSession: async sessionId => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
    };
    const speech = { speak: vi.fn(), beginStreaming: vi.fn(), appendStreamingText: vi.fn(), completeStreaming: vi.fn(),
      stop: vi.fn(), toggle: vi.fn(), dispose: vi.fn(), discard: vi.fn() };
    const observed = createCallbacks();
    const controller = new DialogueController(gateway, observed.callbacks, speech);
    await controller.initialize();
    expect(controller.send("テスト")).toBe(true);
    await vi.waitFor(() => expect(speech.appendStreamingText).toHaveBeenCalledWith("こん"));
    speech.stop.mockClear();
    controller.toggleSpeech();
    expect(speech.stop).toHaveBeenCalledOnce();
    expect(speech.toggle).not.toHaveBeenCalled();
    expect(cancelActiveDialogue).not.toHaveBeenCalled();
    expect(observed.busy.at(-1)).toBe(true);
    finish();
    await vi.waitFor(() => expect(observed.completedAssistantMessages).toEqual(["こんにちは。"]));
    expect(observed.errors).toEqual([]);
    controller.dispose();
  });

  it("discards a backend-cancelled NDJSON turn, offering only an explicit retry", async () => {
    const firstDraft = "前の決定を教えて";
    const requests: string[] = [];
    const client = new DialogueClient(async (input, init) => {
      if (String(input).endsWith("/health")) {
        return Response.json({ ...READY_HEALTH, persistent_memory_enabled: false });
      }
      expect(String(input)).toBe("/api/dialogue/stream");
      const body = JSON.parse(String(init?.body)) as { message: string };
      requests.push(body.message);
      return new Response([
        { type: "start", request_id: "request-1", provider: "mock", model: "mock-v1" },
        { type: "text_delta", delta: requests.length === 1 ? "確定前の文。" : RESPONSE.reply, elapsed_ms: 1 },
        ...(requests.length === 1 ? [{
          type: "error",
          error: { code: "dialogue_cancelled", message: "応答生成を停止しました。", request_id: "request-1" },
        }] : []),
        { type: "complete", response: RESPONSE },
      ].map(event => JSON.stringify(event)).join("\n") + "\n");
    });
    const speech = { speak: vi.fn(), beginStreaming: vi.fn(), appendStreamingText: vi.fn(), completeStreaming: vi.fn(),
      stop: vi.fn(), toggle: vi.fn(), dispose: vi.fn(), discard: vi.fn() };
    const observed = createCallbacks();
    const rejected = vi.fn();
    const committed = vi.fn();
    const controller = new DialogueController(client, {
      ...observed.callbacks, onRejectedDraft: rejected, onTurnCommitted: committed,
    }, speech);
    try {
      await controller.initialize();
      expect(controller.send(firstDraft)).toBe(true);
      await vi.waitFor(() => expect(observed.busy.at(-1)).toBe(false));
      expect(speech.appendStreamingText).toHaveBeenCalledExactlyOnceWith("確定前の文。");
      expect(speech.discard).toHaveBeenCalledExactlyOnceWith(true);
      expect(speech.completeStreaming).not.toHaveBeenCalled();
      expect(observed.partialDiscards).toBe(2);
      expect(observed.completedAssistantMessages).toEqual([]);
      expect(observed.cancellations).toBe(1);
      expect(observed.states.at(-1)).toBe("idle");
      expect(observed.errors).toEqual([]);
      expect(committed).not.toHaveBeenCalled();
      expect(rejected).toHaveBeenCalledExactlyOnceWith(firstDraft);
      expect(requests).toEqual([firstDraft]);

      expect(controller.send(firstDraft)).toBe(true);
      await vi.waitFor(() => expect(observed.completedAssistantMessages).toEqual([RESPONSE.reply]));
      expect(requests).toEqual([firstDraft, firstDraft]);
      expect(committed).toHaveBeenCalledOnce();
      expect(speech.completeStreaming).toHaveBeenCalledOnce();
    } finally {
      controller.dispose();
    }
  });

  it("cancels an active response without adding an assistant message or error", async () => {
    const cancelActiveDialogue = vi.fn(async (sessionId: string) => ({
      session_id: sessionId,
      cancelled: true,
    }));
    const gateway: DialogueGateway = {
      ...MEMORY_GATEWAY,
      getHealth: async () => READY_HEALTH,
      sendMessage: async (_message, _sessionId, _responseStyle, signal) =>
        new Promise<DialogueResponse>((_resolve, reject) => {
          signal?.addEventListener(
            "abort",
            () => reject(signal.reason ?? new DOMException("Aborted", "AbortError")),
            { once: true },
          );
        }),
      cancelActiveDialogue,
      resetSession: async (sessionId) => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
    };
    const speech: SpeechOutput = {
      speak: vi.fn(),
      toggle: vi.fn(),
      stop: vi.fn(),
      dispose: vi.fn(),
    };
    const observed = createCallbacks();
    const controller = new DialogueController(gateway, observed.callbacks, speech);

    await controller.initialize();
    expect(controller.send("途中で止める")).toBe(true);
    await vi.waitFor(() => expect(observed.busy).toEqual([true]));
    expect(controller.cancelResponse()).toBe(true);
    await vi.waitFor(() => expect(observed.busy).toEqual([true, false]));

    expect(cancelActiveDialogue).toHaveBeenCalledWith(expect.stringMatching(/^[a-f0-9]{32}$/));
    expect(observed.messages).toEqual([["user", "途中で止める"]]);
    expect(observed.errors).toEqual([]);
    expect(observed.cancellations).toBe(1);
    expect(observed.states.at(-1)).toBe("idle");
    expect(speech.stop).toHaveBeenCalledTimes(3);
    expect(speech.speak).not.toHaveBeenCalled();
    controller.dispose();
  });

  it("does not claim cancellation when the backend has no active generation", async () => {
    let finishResponse = (): void => undefined;
    const gateway: DialogueGateway = {
      ...MEMORY_GATEWAY,
      getHealth: async () => READY_HEALTH,
      sendMessage: async () =>
        new Promise<DialogueResponse>((resolve) => {
          finishResponse = () => resolve(RESPONSE);
        }),
      cancelActiveDialogue: async (sessionId) => ({ session_id: sessionId, cancelled: false }),
      resetSession: async (sessionId) => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
    };
    const observed = createCallbacks();
    const controller = new DialogueController(gateway, observed.callbacks);

    await controller.initialize();
    expect(controller.send("停止対象がない場合")).toBe(true);
    await vi.waitFor(() => expect(observed.busy).toEqual([true]));
    expect(controller.cancelResponse()).toBe(true);
    finishResponse();
    await vi.waitFor(() => expect(observed.busy).toEqual([true, false]));

    expect(observed.cancellations).toBe(0);
    expect(observed.errors).toEqual([]);
    expect(observed.memoryNotices.at(-1)).toContain("既に完了していたため");
    expect(observed.messages).toContainEqual(["assistant", "こんにちは。"]);
    controller.dispose();
  });

  it("sends only the explicitly selected response style", async () => {
    const sentStyles: string[] = [];
    const gateway: DialogueGateway = {
      ...MEMORY_GATEWAY,
      getHealth: async () => READY_HEALTH,
      sendMessage: async (_message, _sessionId, responseStyle) => {
        sentStyles.push(responseStyle);
        return { ...RESPONSE, response_style: responseStyle };
      },
      resetSession: async (sessionId) => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
    };
    const observed = createCallbacks();
    const controller = new DialogueController(gateway, observed.callbacks);

    await controller.initialize();
    expect(controller.setResponseStyle("beginner")).toBe(true);
    expect(controller.send("仕組みを教えて")).toBe(true);
    await vi.waitFor(() => expect(sentStyles).toEqual(["beginner"]));

    controller.dispose();
  });

  it("moves the avatar through thinking, explaining, and idle", async () => {
    vi.useFakeTimers();
    const gateway: DialogueGateway = {
      ...MEMORY_GATEWAY,
      getHealth: async () => READY_HEALTH,
      sendMessage: async () => RESPONSE,
      resetSession: async (sessionId) => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
    };
    const observed = createCallbacks();
    const controller = new DialogueController(gateway, observed.callbacks);

    await controller.initialize();
    expect(controller.send(" こんにちは ")).toBe(true);
    await vi.runAllTicks();

    expect(observed.connections).toEqual([READY_HEALTH]);
    expect(observed.messages).toEqual([
      ["user", "こんにちは"],
      ["assistant", "こんにちは。"],
    ]);
    expect(observed.states.slice(0, 2)).toEqual(["thinking", "explaining"]);
    expect(observed.busy).toEqual([true, false]);
    expect(observed.latencies).toHaveLength(1);
    expect(observed.latencies[0]).toBeGreaterThanOrEqual(0);
    expect(observed.memories).toEqual([
      [0, 10],
      [1, 10],
    ]);

    await vi.runAllTimersAsync();
    expect(observed.states.at(-1)).toBe("idle");
    controller.dispose();
    vi.useRealTimers();
  });

  it("shows a safe error and switches the avatar to error", async () => {
    const gateway: DialogueGateway = {
      ...MEMORY_GATEWAY,
      getHealth: async () => READY_HEALTH,
      sendMessage: async () => {
        throw new DialogueApiError("通信に失敗しました。", 503, "unavailable", "req-2");
      },
      resetSession: async (sessionId) => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
    };
    const observed = createCallbacks();
    const controller = new DialogueController(gateway, observed.callbacks);

    await controller.initialize();
    expect(controller.send("テスト")).toBe(true);
    await vi.waitFor(() => expect(observed.busy).toEqual([true, false]));

    expect(observed.errors).toEqual(["通信に失敗しました。（Request ID: req-2）"]);
    expect(observed.states).toContain("error");
    controller.dispose();
  });

  it("hands a successful text reply to speech without coupling it to text success", async () => {
    const gateway: DialogueGateway = {
      ...MEMORY_GATEWAY,
      getHealth: async () => READY_HEALTH,
      sendMessage: async () => RESPONSE,
      resetSession: async (sessionId) => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
    };
    const speech: SpeechOutput = {
      speak: vi.fn(),
      toggle: vi.fn(),
      stop: vi.fn(),
      dispose: vi.fn(),
    };
    const observed = createCallbacks();
    const controller = new DialogueController(gateway, observed.callbacks, speech);

    await controller.initialize();
    expect(controller.send("テスト")).toBe(true);
    await vi.waitFor(() =>
      expect(speech.speak).toHaveBeenCalledWith("こんにちは。", RESPONSE.performance, expect.any(Function)),
    );

    expect(observed.messages).toContainEqual(["assistant", "こんにちは。"]);
    expect(observed.states).toEqual(["thinking", "explaining"]);
    expect(observed.performances).toEqual([RESPONSE.performance]);
    controller.toggleSpeech();
    expect(speech.toggle).toHaveBeenCalledOnce();
    controller.dispose();
    expect(speech.dispose).toHaveBeenCalledOnce();
  });

  it("uses the bounded performance plan to select an emotional avatar state", async () => {
    const happyResponse: DialogueResponse = {
      ...RESPONSE,
      performance: {
        emotion: "happy",
        intensity: 0.64,
        gesture: "soft_bounce",
        voice_style: "bright",
        cues: [],
      },
    };
    const gateway: DialogueGateway = {
      ...MEMORY_GATEWAY,
      getHealth: async () => READY_HEALTH,
      sendMessage: async () => happyResponse,
      resetSession: async (sessionId) => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
    };
    const observed = createCallbacks();
    const controller = new DialogueController(gateway, observed.callbacks);

    await controller.initialize();
    expect(controller.send("こんにちは")).toBe(true);
    await vi.waitFor(() => expect(observed.states).toContain("happy"));

    expect(observed.performances).toEqual([happyResponse.performance]);
    expect(observed.continuities).toEqual([happyResponse.continuity]);
    controller.dispose();
  });

  it("clears backend memory and rotates the session id for a new conversation", async () => {
    const sentSessions: string[] = [];
    const resetSessions: string[] = [];
    const sessionIds = ["session-first-0001", "session-second-0002"];
    const gateway: DialogueGateway = {
      ...MEMORY_GATEWAY,
      getHealth: async () => READY_HEALTH,
      sendMessage: async (_message, sessionId) => {
        sentSessions.push(sessionId);
        return { ...RESPONSE, session_id: sessionId };
      },
      resetSession: async (sessionId) => {
        resetSessions.push(sessionId);
        return { session_id: sessionId, cleared_turns: 1, cleared_emotional_state: true };
      },
    };
    const observed = createCallbacks();
    const controller = new DialogueController(gateway, observed.callbacks, null, () => sessionIds.shift() ?? "fallback-session-0003");

    await controller.initialize();
    expect(controller.send("最初の話")).toBe(true);
    await vi.waitFor(() => expect(sentSessions).toEqual(["session-first-0001"]));
    await vi.waitFor(() => expect(observed.busy.at(-1)).toBe(false));

    expect(controller.resetConversation()).toBe(true);
    await vi.waitFor(() => expect(resetSessions).toEqual(["session-first-0001"]));
    await vi.waitFor(() => expect(observed.conversationResets).toBe(1));

    expect(controller.send("新しい話")).toBe(true);
    await vi.waitFor(() => expect(sentSessions).toEqual(["session-first-0001", "session-second-0002"]));
    expect(observed.memories.at(-2)).toEqual([0, 10]);
    controller.dispose();
  });

  it("adds and refreshes owner-managed persistent memory", async () => {
    const stored: PersistentMemoryItem[] = [];
    const gateway: DialogueGateway = {
      ...MEMORY_GATEWAY,
      getHealth: async () => READY_HEALTH,
      sendMessage: async () => RESPONSE,
      resetSession: async (sessionId) => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
      listMemories: async () => ({ items: [...stored], total: stored.length }),
      createMemory: async (content) => {
        const item = { ...MEMORY_ITEM, content };
        stored.push(item);
        return { item, created: true };
      },
    };
    const observed = createCallbacks();
    const controller = new DialogueController(gateway, observed.callbacks);

    await controller.initialize();
    expect(controller.addPersistentMemory(" 好きな色は青 ")).toBe(true);
    await vi.waitFor(() => expect(observed.memoryBusy).toEqual([true, false]));

    expect(observed.persistentMemories.at(-1)).toEqual([{ ...MEMORY_ITEM, content: "好きな色は青" }]);
    expect(observed.memoryNotices).toEqual(["記憶を追加しました。"]);
    controller.dispose();
  });

  it("refreshes shared memories after approval but does not record one when memory is off", async () => {
    const stored: PersistentMemoryItem[] = [];
    const save = vi.fn(async () => {
      const item = { ...MEMORY_ITEM, content: "青いランプを選んだ" };
      stored.push(item);
      return { item, created: true };
    });
    const observed = createCallbacks();
    const controller = new DialogueController({
      ...MEMORY_GATEWAY,
      getHealth: async () => READY_HEALTH,
      sendMessage: async () => RESPONSE,
      resetSession: async (sessionId) => ({ session_id: sessionId, cleared_turns: 0, cleared_emotional_state: false }),
      createSharedDecision: save,
      listMemories: async () => ({ items: [...stored], total: stored.length }),
    }, observed.callbacks);
    await controller.initialize();
    const draft = { topic: "照明", choice: "青いランプ", reason: "夜の机に合う" };
    controller.setDialogueOptions({ use_persistent_memory: false });
    await expect(controller.saveSharedDecision(draft)).resolves.toBeNull();
    expect(save).not.toHaveBeenCalled();
    controller.setDialogueOptions({ use_persistent_memory: true });
    await expect(controller.saveSharedDecision(draft)).resolves.toBe(true);
    expect(save).toHaveBeenCalledTimes(1);
    expect(observed.persistentMemories.at(-1)).toEqual(stored);
    controller.dispose();
  });
});
