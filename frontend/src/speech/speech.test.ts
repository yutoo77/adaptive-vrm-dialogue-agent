import { describe, expect, it, vi } from "vitest";

import { SpeechApiError, SpeechClient } from "./SpeechClient";
import {
  getVoicePlaybackRate,
  resolveSpeechDurationMs,
  SpeechController,
  type SpeechAudio,
  type SpeechCallbacks,
  type SpeechGateway,
  type SpeechStageIntervalEvent,
  type LipSyncOutput,
} from "./SpeechController";
import type { SpeechHealth, SpeechRateAdjustment, SpeechStatus, SpeechSynthesisResult, SpeechTiming, VoiceSettings } from "./types";
import { StreamingSpeechSegmenter } from "./StreamingSpeechSegmenter";
import { getSegmentPlaybackRate } from "./SpeechPlayback";
import type { SpeechPipelineTiming } from "./pipelineTiming";

const WAV_BYTES = new Uint8Array([
  82, 73, 70, 70, 0, 0, 0, 0, 87, 65, 86, 69, 102, 109, 116, 32,
]);
const READY_HEALTH: SpeechHealth = {
  status: "ready",
  provider: "voicevox",
  speaker_id: 7,
  engine_version: "0.25.2",
  speaker_name: "テスト話者",
  style_name: "ノーマル",
  credit: "VOICEVOX:テスト話者",
  message: "ready",
};

it("keeps first audio and synthesis ahead with a cancellable gap before subsequent phrases", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] });
  const audio: FakeAudio[] = [];
  const timing: SpeechPipelineTiming[] = [];
  const stage: SpeechStageIntervalEvent[] = [];
  const synthesize = vi.fn(async () => ({ audio: new Blob([WAV_BYTES]), timing: null, ratePercent: 94 }));
  const observed = createObservedCallbacks();
  const controller = new SpeechController(createGateway({ synthesize }), {
    ...observed.callbacks, onPipelineTiming: (event) => timing.push(event), onStageInterval: (event) => stage.push(event),
  }, null,
    () => { const item = new FakeAudio(); audio.push(item); return item; },
    { createObjectURL: () => "blob:cadence", revokeObjectURL: vi.fn() });
  try {
    const text = "最初の文を話します。次の文も続けます。三つめの文で終わります。";
    controller.beginStreaming();
    controller.setSpeechCadence(360);
    controller.appendStreamingText(text);
    controller.completeStreaming(text);
    await vi.advanceTimersByTimeAsync(0);
    expect(synthesize).toHaveBeenCalledTimes(3);
    expect(audio[0]?.play).toHaveBeenCalledOnce();
    audio[0]?.emit("ended");
    await vi.advanceTimersByTimeAsync(359);
    expect(audio[1]?.play).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(audio[1]?.play).toHaveBeenCalledOnce();
    expect(timing.filter(({ phase, segmentIndex }) => segmentIndex === 1 && phase.startsWith("cadence_")).map(
      ({ phase, atMs }) => [phase, atMs],
    )).toEqual([["cadence_wait_started", 0], ["cadence_wait_completed", 360]]);
    expect(timing.find((event) => event.phase === "play_started" && event.segmentIndex === 1)).toMatchObject({
      synthesisRatePercent: 94, cadenceWaitMs: 360,
    });
    expect(stage.at(-1)).toMatchObject({ type: "started", segmentIndex: 1, synthesisRatePercent: 94, cadenceWaitMs: 360 });
    audio[1]?.emit("ended");
    await vi.advanceTimersByTimeAsync(0);
    controller.stop();
    await vi.advanceTimersByTimeAsync(1000);
    expect(audio[2]?.play).not.toHaveBeenCalled();
    expect(observed.statuses.at(-1)?.state).toBe("stopped");

    const replayStart = audio.length;
    controller.toggle();
    await vi.advanceTimersByTimeAsync(0);
    expect(audio[replayStart]?.play).toHaveBeenCalledOnce();
    audio[replayStart]?.emit("ended");
    await vi.advanceTimersByTimeAsync(359);
    expect(audio[replayStart + 1]).toBeUndefined();
    await vi.advanceTimersByTimeAsync(1);
    expect(audio[replayStart + 1]?.play).toHaveBeenCalledOnce();
    expect(stage.at(-1)).toMatchObject({ type: "started", segmentIndex: 1, replay: true });
    expect(stage.at(-1)).not.toHaveProperty("synthesisRatePercent");
    expect(stage.at(-1)).not.toHaveProperty("cadenceWaitMs");

    const newTurn = audio.length;
    controller.beginStreaming(); // The approved gap is per turn, not retained in a new conversation.
    controller.appendStreamingText(text);
    controller.completeStreaming(text);
    await vi.advanceTimersByTimeAsync(0);
    audio[newTurn]?.emit("ended");
    await vi.advanceTimersByTimeAsync(0);
    expect(audio[newTurn + 1]?.play).toHaveBeenCalledOnce();
  } finally {
    controller.dispose();
    vi.useRealTimers();
  }
});

it("counts slow synthesis toward an approved pause rather than stacking another pause on top", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] });
  const audio: FakeAudio[] = [];
  const timing: SpeechPipelineTiming[] = [];
  const observed = createObservedCallbacks();
  const synthesis = createGateway().synthesize;
  const controller = new SpeechController(createGateway({
    synthesize: async (text, signal, voice, report) => {
      if (text === "二文目。") await new Promise<void>((resolve) => setTimeout(resolve, 200));
      return synthesis(text, signal, voice, report);
    },
  }), { ...observed.callbacks, onPipelineTiming: (event) => timing.push(event) }, null,
  () => { const next = new FakeAudio(); audio.push(next); return next; },
  { createObjectURL: () => "blob:gap", revokeObjectURL: vi.fn() });
  try {
    controller.beginStreaming();
    controller.setSpeechCadence(120);
    controller.appendStreamingText("一文目。二文目。");
    controller.completeStreaming("一文目。二文目。");
    await vi.advanceTimersByTimeAsync(0);
    audio[0]?.emit("ended");
    await vi.advanceTimersByTimeAsync(199);
    expect(audio).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(audio[1]?.play).toHaveBeenCalledOnce();
    expect(timing.find(({ segmentIndex, phase }) => segmentIndex === 1 && phase === "play_started")?.gapMs).toBe(200);
    expect(timing.some(({ phase }) => phase.startsWith("cadence_wait"))).toBe(false);
  } finally {
    controller.dispose();
    vi.useRealTimers();
  }
});

it("keeps one voice through sentences and final-text corrections; edits affect the next response", async () => {
  const settings = { speaker_id: 14, speed_scale: 0.96, pitch_scale: -0.01, intonation_scale: 0.94 };
  const selected: Array<VoiceSettings | undefined> = [];
  const observed = createObservedCallbacks();
  const controller = new SpeechController(createGateway({
    synthesize: async (_text, _signal, voice) => {
      selected.push(voice);
      return { audio: new Blob([WAV_BYTES], { type: "audio/wav" }), timing: null };
    },
  }), observed.callbacks, null, () => new FakeAudio(), {
    createObjectURL: () => "blob:voice-test", revokeObjectURL: vi.fn(),
  });
  controller.setVoiceSettings(settings);
  controller.beginStreaming();
  controller.appendStreamingText("最初の文。");
  await vi.waitFor(() => expect(selected).toHaveLength(1));
  controller.setVoiceSettings({ ...settings, speaker_id: 3, speed_scale: 1.2 });
  controller.appendStreamingText("次の文。");
  await vi.waitFor(() => expect(selected).toHaveLength(2));
  expect(selected).toEqual([settings, settings]);
  controller.completeStreaming("最初の文。訂正された文。");
  await vi.waitFor(() => expect(selected).toHaveLength(3));
  expect(selected[2]).toEqual(settings);
  controller.speak("新しい声で話す文。");
  await vi.waitFor(() => expect(selected).toHaveLength(4));
  expect(selected[3]).toEqual({ ...settings, speaker_id: 3, speed_scale: 1.2 });
  controller.dispose();
});

class FakeAudio implements SpeechAudio {
  public currentTime = 0;
  public playbackRate = 1;
  public readonly duration: number;
  public readonly play: () => Promise<void>;
  public readonly pause = vi.fn();
  private readonly listeners = new Map<"ended" | "error", () => void>();

  public constructor(play: () => Promise<void> = async () => undefined, duration = 4) {
    this.play = vi.fn(play);
    this.duration = duration;
  }

  public addEventListener(type: "ended" | "error", listener: () => void): void {
    this.listeners.set(type, listener);
  }

  public emit(type: "ended" | "error"): void {
    this.listeners.get(type)?.();
  }
}

function createObservedCallbacks() {
  const statuses: SpeechStatus[] = [];
  const playback: Array<{ readonly type: string; readonly durationMs?: number }> = [];
  const warnings: string[] = [];
  const latencies: number[] = [];
  const callbacks: SpeechCallbacks = {
    onStatusChange: (status) => statuses.push(status),
    onPlaybackChange: (event) => playback.push(event),
    onWarning: (message) => warnings.push(message),
    onLatency: (latencyMs) => latencies.push(latencyMs),
  };
  return { callbacks, statuses, playback, warnings, latencies };
}

function createGateway(overrides: Partial<SpeechGateway> = {}): SpeechGateway {
  return {
    getHealth: async () => READY_HEALTH,
    synthesize: async (): Promise<SpeechSynthesisResult> => ({
      audio: new Blob([WAV_BYTES], { type: "audio/wav" }),
      timing: null,
    }),
    ...overrides,
  };
}

function deferredBoolean() {
  let resolve!: (value: boolean) => void;
  const promise = new Promise<boolean>((complete) => { resolve = complete; });
  return { promise, resolve };
}

describe("SpeechClient", () => {
  it("keeps the timeout and caller cancellation active after response headers", async () => {
    const fetch = vi.fn<NonNullable<ConstructorParameters<typeof SpeechClient>[0]>>().mockImplementation(async () => new Response(
      new ReadableStream<Uint8Array>({ start: (sink) => sink.enqueue(WAV_BYTES.slice(0, 4)) }),
      { headers: { "content-type": "audio/wav" } },
    ));
    const timed = new SpeechClient(fetch, "/api", 30);
    await expect(timed.synthesize("未完了のWAV")).rejects.toMatchObject({ code: "client_timeout" });
    expect((fetch.mock.calls[0]?.[1]?.signal)?.aborted).toBe(true);

    const owner = new AbortController();
    const hanging = new SpeechClient(fetch, "/api", 5000).synthesize("停止したWAV", owner.signal);
    const result = expect(hanging).rejects.toMatchObject({ name: "AbortError" });
    await Promise.resolve();
    owner.abort();
    await result;
    expect((fetch.mock.calls[1]?.[1]?.signal)?.aborted).toBe(true);
    await expect(timed.synthesize("既に取消済み", owner.signal)).rejects.toMatchObject({ name: "AbortError" });
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("requests WAV audio from the backend and validates its header", async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      expect(init?.method).toBe("POST");
      expect(init?.body).toBe(JSON.stringify({ text: "こんにちは" }));
      return new Response(WAV_BYTES, {
        status: 200,
        headers: {
          "content-type": "audio/wav",
          "x-speech-timing-version": "1",
          "x-speech-duration-ms": "4000",
          "x-speech-phrase-boundaries": "1200,2600",
          "x-speech-visemes": "o:100:300,i:450:250,a:800:350",
        },
      });
    });
    const client = new SpeechClient(fetchMock, "/api", 1000);
    const receive = vi.fn();

    const result = await client.synthesize("こんにちは", undefined, undefined, receive);

    expect(receive.mock.calls).toEqual([["response_headers"], ["audio_received"], ["wav_validated"]]);
    expect(result.audio.type).toBe("audio/wav");
    expect(result.audio.size).toBe(WAV_BYTES.byteLength);
    expect(result.timing).toEqual({
      durationMs: 4000,
      phraseBoundariesMs: [1200, 2600],
      visemes: [
        { viseme: "o", startMs: 100, durationMs: 300 },
        { viseme: "i", startMs: 450, durationMs: 250 },
        { viseme: "a", startMs: 800, durationMs: 350 },
      ],
    });
  });

  it("acknowledges a rate only from the successfully returned WAV's bounded header", async () => {
    const adjustment = { percent: 92, source: "approved" } as const;
    const fetch = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      expect(JSON.parse(String(init?.body))?.rate_adjustment).toEqual(adjustment);
      return new Response(WAV_BYTES, { headers: { "content-type": "audio/wav", "x-speech-rate-percent": "130" } });
    });
    expect((await new SpeechClient(fetch).synthesize("速度の確認。", undefined, undefined, undefined, adjustment)).ratePercent)
      .toBe(130); // The manual base can win even though the requested adjustment was 92%.
  });

  it("uses the safe backend speech error and request ID", async () => {
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          detail: {
            code: "voicevox_unreachable",
            message: "VOICEVOXを起動してください。",
            request_id: "speech-1",
          },
        }),
        { status: 503, headers: { "content-type": "application/json" } },
      ),
    );
    const client = new SpeechClient(fetchMock, "/api", 1000);
    const receive = vi.fn();

    await expect(client.synthesize("テスト", undefined, undefined, receive)).rejects.toMatchObject({
      message: "VOICEVOXを起動してください。",
      status: 503,
      code: "voicevox_unreachable",
      requestId: "speech-1",
    });
    expect(receive.mock.calls).toEqual([["response_headers"]]);
  });

  it("keeps valid WAV playback while discarding malformed optional timing metadata", async () => {
    const client = new SpeechClient(
      async () =>
        new Response(WAV_BYTES, {
          status: 200,
          headers: {
            "content-type": "audio/wav",
            "x-speech-timing-version": "1",
            "x-speech-duration-ms": "1000",
            "x-speech-phrase-boundaries": "700,300",
            "x-speech-visemes": "run_shell:0:100",
          },
        }),
      "/api",
      1000,
    );

    const result = await client.synthesize("Fallbackテスト");

    expect(result.audio.size).toBe(WAV_BYTES.byteLength);
    expect(result.timing).toEqual({ durationMs: 1000, phraseBoundariesMs: [], visemes: [] });
  });
});

it("waits for meaningful punctuation instead of splitting a long word at the chunk target", () => {
  const segmenter = new StreamingSpeechSegmenter();
  const raw = "前".repeat(119) + "🍵" + "後".repeat(115);
  expect(segmenter.push(raw)).toEqual([]);
  expect(segmenter.push("。")).toEqual([raw + "。"]);
  expect(segmenter.complete()).toEqual([]);
});

it("uses a safe soft break without turning a number or time into two clips", () => {
  const segmenter = new StreamingSpeechSegmenter();
  const leading = "前".repeat(41) + "、";
  const longEnd = "後".repeat(52) + "12,345 16:30" + "後".repeat(22);
  expect(segmenter.push(leading + longEnd)).toEqual([leading]);
  expect(segmenter.complete()).toEqual([longEnd]);
});

it("keeps quote closers from later deltas with the spoken sentence without holding ordinary text", () => {
  const segmenter = new StreamingSpeechSegmenter();
  expect(segmenter.push("先にひとつ。")).toEqual(["先にひとつ。"]);
  expect(segmenter.push("「この文です。")).toEqual([]);
  expect(segmenter.push("」")).toEqual(["「この文です。」"]);
  expect(segmenter.push("『もうひとつ。")).toEqual([]);
  expect(segmenter.push("二つ目です。")).toEqual([]);
  expect(segmenter.push("』")).toEqual(["『もうひとつ。二つ目です。』"]);
  expect(segmenter.complete()).toEqual([]);
});

it("lets browser media preparation overlap Lip Sync without allowing premature playback", async () => {
  const events: SpeechPipelineTiming[] = [];
  const media: FakeAudio[] = [];
  const lipsReady = deferredBoolean();
  const observed = createObservedCallbacks();
  const realSynthesize = createGateway().synthesize;
  const gateway = createGateway({
    synthesize: async (text, signal, voice, report) => {
      report?.("response_headers");
      const result = await realSynthesize(text, signal, voice);
      report?.("audio_received");
      report?.("wav_validated");
      return result;
    },
  });
  const controller = new SpeechController(gateway, {
    ...observed.callbacks, onPipelineTiming: (event) => events.push(event),
  }, {
    prepare: vi.fn().mockReturnValueOnce(lipsReady.promise).mockResolvedValue(true),
    start: vi.fn(() => true), stop: vi.fn(), dispose: vi.fn(),
  }, () => { const audio = new FakeAudio(); media.push(audio); return audio; }, {
    createObjectURL: () => "blob:timed", revokeObjectURL: vi.fn(),
  });
  try {
    controller.beginStreaming();
    controller.appendStreamingText("待たせない準備をします");
    expect(events.map(({ phase }) => phase)).toEqual(["first_text"]);
    controller.appendStreamingText("。次の文です。");
    controller.completeStreaming("待たせない準備をします。次の文です。");
    await vi.waitFor(() => expect(media).toHaveLength(1));
    const firstPhases = () => events.filter(({ segmentIndex }) => segmentIndex === 0).map(({ phase }) => phase);
    expect(firstPhases()).toEqual([
      "segment_ready", "synthesis_started", "response_headers", "audio_received", "wav_validated",
      "synthesis_ready", "media_created",
    ]);
    expect(media[0]?.play).not.toHaveBeenCalled();
    lipsReady.resolve(true);
    await vi.waitFor(() => expect(firstPhases().at(-1)).toBe("play_started"));
    expect(firstPhases().slice(-3)).toEqual(["lip_sync_ready", "play_requested", "play_started"]);
    media[0]?.emit("ended");
    await vi.waitFor(() => expect(events.find(({ phase, segmentIndex }) =>
      phase === "play_started" && segmentIndex === 1)?.gapMs).toBeGreaterThanOrEqual(0));
    expect(firstPhases().at(-1)).toBe("play_completed");
    expect(events.every(({ operationId, atMs }) => operationId === events[0]?.operationId && atMs >= 0)).toBe(true);
    expect(events.every((event) => Object.keys(event).every((key) =>
      ["operationId", "segmentIndex", "phase", "atMs", "gapMs", "playbackRate"].includes(key)))).toBe(true);
  } finally {
    controller.dispose();
  }
});

describe("SpeechController", () => {
  it("applies a bounded voice-style tempo without changing the generated WAV", () => {
    expect(
      getVoicePlaybackRate({ emotion: "happy", intensity: 0.5, gesture: "soft_bounce", voice_style: "bright", cues: [] }),
    ).toBeCloseTo(1.03);
    expect(
      getVoicePlaybackRate({ emotion: "gentle", intensity: 1, gesture: "small_nod", voice_style: "gentle", cues: [] }),
    ).toBeCloseTo(0.93);
  });

  it("reports the resolved speaker, style, and credit after health check", async () => {
    const observed = createObservedCallbacks();
    const controller = new SpeechController(createGateway(), observed.callbacks);

    await controller.initialize();

    expect(observed.statuses.at(-1)).toEqual({
      state: "available",
      message: "VOICEVOX:テスト話者 / ノーマル v0.25.2 / ID 7",
      action: "none",
    });
  });

  it("moves through generation, playback, completion, and replay readiness", async () => {
    const audio = new FakeAudio();
    const observed = createObservedCallbacks();
    const revoke = vi.fn();
    const onStarted = vi.fn();
    const controller = new SpeechController(
      createGateway(),
      observed.callbacks,
      null,
      () => audio,
      { createObjectURL: () => "blob:test", revokeObjectURL: revoke },
    );

    controller.speak(
      "こんにちは",
      {
        emotion: "happy",
        intensity: 0.5,
        gesture: "soft_bounce",
        voice_style: "bright",
        cues: [],
      },
      onStarted,
    );
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("playing"));
    expect(observed.playback).toEqual([{ type: "started", durationMs: 3883, phraseBoundariesMs: [] }]);
    expect(audio.playbackRate).toBeCloseTo(1.03);
    expect(observed.latencies).toHaveLength(1);
    expect(observed.latencies[0]).toBeGreaterThanOrEqual(0);
    expect(onStarted).toHaveBeenCalledOnce();

    audio.emit("ended");
    expect(observed.statuses.at(-1)).toMatchObject({ state: "ready", action: "replay" });
    expect(observed.playback).toEqual([
      { type: "started", durationMs: 3883, phraseBoundariesMs: [] },
      { type: "completed" },
    ]);
    expect(revoke).toHaveBeenCalledWith("blob:test");
  });

  it("passes the initiative rate to synthesis but still gates playback", async () => {
    const audio = new FakeAudio();
    const observed = createObservedCallbacks();
    const expected = { percent: 92, source: "approved" } as const;
    const synthesize = vi.fn(async (_text, _signal, _voice, _transfer, adjustment) => {
      expect(adjustment).toEqual(expected);
      return { audio: new Blob([WAV_BYTES]), timing: null };
    });
    const controller = new SpeechController(createGateway({ synthesize }), observed.callbacks,
      null, () => audio, { createObjectURL: () => "blob:initiative", revokeObjectURL: vi.fn() });
    const authorize = vi.fn(async () => false);
    controller.speak("今日はゆっくり話そうか？", undefined, undefined, authorize, expected);
    await vi.waitFor(() => expect(authorize).toHaveBeenCalledOnce());
    expect(synthesize).toHaveBeenCalledOnce();
    expect(audio.play).not.toHaveBeenCalled();
    controller.dispose();
  });

  it("stops active playback while retaining audio for replay", async () => {
    const audio = new FakeAudio();
    const observed = createObservedCallbacks();
    const controller = new SpeechController(
      createGateway(),
      observed.callbacks,
      null,
      () => audio,
      { createObjectURL: () => "blob:test", revokeObjectURL: vi.fn() },
    );

    controller.speak("停止テスト");
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("playing"));
    controller.toggle();

    expect(audio.pause).toHaveBeenCalledOnce();
    expect(audio.currentTime).toBe(0);
    expect(observed.statuses.at(-1)).toMatchObject({ state: "stopped", action: "replay" });
    expect(observed.playback.at(-1)).toEqual({ type: "stopped" });
  });

  it("keeps generated audio replayable when browser autoplay is blocked", async () => {
    const blockedAudio = new FakeAudio(async () => {
      throw new DOMException("blocked", "NotAllowedError");
    });
    const replayAudio = new FakeAudio();
    const audios = [blockedAudio, replayAudio];
    const observed = createObservedCallbacks();
    const controller = new SpeechController(
      createGateway(),
      observed.callbacks,
      null,
      () => audios.shift() ?? replayAudio,
      { createObjectURL: () => "blob:test", revokeObjectURL: vi.fn() },
    );

    controller.speak("自動再生テスト");
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("ready"));
    expect(observed.statuses.at(-1)?.action).toBe("replay");
    expect(observed.statuses.at(-1)?.reason).toBe("autoplay-blocked");
    const statusesAfterBlocked = observed.statuses.length;
    const playbackAfterBlocked = observed.playback.length;
    // Revoking the rejected media URL can deliver an error after cleanup.
    blockedAudio.emit("error");
    blockedAudio.emit("ended");
    expect(observed.statuses).toHaveLength(statusesAfterBlocked);
    expect(observed.playback).toHaveLength(playbackAfterBlocked);
    expect(observed.statuses.at(-1)?.reason).toBe("autoplay-blocked");

    controller.toggle();
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("playing"));
    expect(replayAudio.play).toHaveBeenCalledOnce();
    expect(observed.statuses.at(-1)).not.toHaveProperty("reason");
    replayAudio.emit("ended");
    expect(observed.statuses.at(-1)).toMatchObject({ state: "ready", action: "replay" });
    expect(observed.statuses.at(-1)).not.toHaveProperty("reason");
    controller.dispose();
  });

  it("ignores late events from stopped audio but reports errors from the current replay", async () => {
    const firstAudio = new FakeAudio();
    const replayAudio = new FakeAudio();
    const audios = [firstAudio, replayAudio];
    const observed = createObservedCallbacks();
    const controller = new SpeechController(createGateway(), observed.callbacks, null,
      () => audios.shift() ?? replayAudio, { createObjectURL: () => "blob:events", revokeObjectURL: vi.fn() });
    controller.speak("音声イベントを確認します。");
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("playing"));
    controller.stop();
    const statusesAfterStop = observed.statuses.length;
    firstAudio.emit("error");
    firstAudio.emit("ended");
    expect(observed.statuses).toHaveLength(statusesAfterStop);
    expect(observed.statuses.at(-1)?.state).toBe("stopped");
    controller.toggle();
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("playing"));
    const statusesDuringReplay = observed.statuses.length;
    firstAudio.emit("error");
    expect(observed.statuses).toHaveLength(statusesDuringReplay);
    replayAudio.emit("error");
    expect(observed.statuses.at(-1)).toMatchObject({ state: "error", action: "replay" });
    expect(observed.playback.at(-1)).toEqual({ type: "failed" });
    expect(observed.warnings.at(-1)).toBe("音声の再生中にエラーが発生しました。");
    const statusesAfterFailure = observed.statuses.length;
    replayAudio.emit("ended");
    expect(observed.statuses).toHaveLength(statusesAfterFailure);
    controller.dispose();
  });

  it("marks streaming autoplay rejection and clears its reason after explicit playback recovers", async () => {
    const blockedAudio = new FakeAudio(async () => { throw new DOMException("blocked", "NotAllowedError"); });
    const replayAudio = new FakeAudio();
    const audios = [blockedAudio, replayAudio];
    const observed = createObservedCallbacks();
    const controller = new SpeechController(createGateway(), observed.callbacks, null,
      () => audios.shift() ?? replayAudio, { createObjectURL: () => "blob:stream", revokeObjectURL: vi.fn() });
    controller.beginStreaming();
    expect(observed.statuses.at(-1)).not.toHaveProperty("reason");
    controller.appendStreamingText("自動再生を確認します。");
    controller.completeStreaming("自動再生を確認します。");
    await vi.waitFor(() => expect(observed.statuses.at(-1)).toMatchObject({
      state: "ready", action: "replay", reason: "autoplay-blocked",
    }));
    controller.toggle();
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("playing"));
    expect(observed.statuses.at(-1)).not.toHaveProperty("reason");
    replayAudio.emit("ended");
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("ready"));
    expect(observed.statuses.at(-1)).not.toHaveProperty("reason");
    controller.dispose();
  });

  it("does not label an explicit replay failure as autoplay blocked", async () => {
    const observed = createObservedCallbacks();
    const controller = new SpeechController(createGateway(), observed.callbacks, null,
      () => new FakeAudio(async () => { throw new DOMException("blocked", "NotAllowedError"); }),
      { createObjectURL: () => "blob:blocked", revokeObjectURL: vi.fn() });
    controller.speak("自動再生を確認します。");
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.reason).toBe("autoplay-blocked"));
    controller.toggle();
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("error"));
    expect(observed.statuses.at(-1)).not.toHaveProperty("reason");
    controller.dispose();
  });

  it("reports unsupported automatic media as a playback error, not an autoplay restriction", async () => {
    const observed = createObservedCallbacks();
    const controller = new SpeechController(createGateway(), observed.callbacks, null,
      () => new FakeAudio(async () => { throw new DOMException("Unsupported WAV", "NotSupportedError"); }),
      { createObjectURL: () => "blob:unsupported", revokeObjectURL: vi.fn() });
    controller.beginStreaming();
    controller.appendStreamingText("対応外の音声を試します。");
    controller.completeStreaming("対応外の音声を試します。");
    await vi.waitFor(() => expect(observed.statuses.at(-1)).toMatchObject({ state: "error", action: "replay" }));
    expect(observed.statuses.at(-1)).not.toHaveProperty("reason");
    expect(observed.playback).toEqual([{ type: "failed" }]);
    controller.dispose();
  });

  it("reports synthesis failure without throwing away the text flow", async () => {
    const observed = createObservedCallbacks();
    const controller = new SpeechController(
      createGateway({
        synthesize: async () => {
          throw new SpeechApiError("VOICEVOXを起動してください。", 503, "voicevox_unreachable");
        },
      }),
      observed.callbacks,
      null,
      () => new FakeAudio(),
      { createObjectURL: () => "blob:test", revokeObjectURL: vi.fn() },
    );

    controller.speak("失敗テスト");
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("error"));

    expect(observed.statuses.at(-1)?.message).toContain("Text回答はそのまま確認できます。");
    expect(observed.warnings).toEqual(["VOICEVOXを起動してください。"]);
    expect(observed.playback.at(-1)).toEqual({ type: "failed" });
  });

  it("prepares, starts, and stops lip sync with the audio lifecycle", async () => {
    const audio = new FakeAudio();
    const observed = createObservedCallbacks();
    const lipSync: LipSyncOutput = {
      prepare: vi.fn(async () => true),
      start: vi.fn(() => true),
      stop: vi.fn(),
      dispose: vi.fn(),
    };
    const controller = new SpeechController(
      createGateway(),
      observed.callbacks,
      lipSync,
      () => audio,
      { createObjectURL: () => "blob:test", revokeObjectURL: vi.fn() },
    );

    controller.speak("Lip Syncテスト");
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("playing"));
    expect(lipSync.prepare).toHaveBeenCalledWith(expect.any(Blob), null);
    expect(lipSync.start).toHaveBeenCalledWith(audio);

    audio.emit("ended");
    expect(lipSync.stop).toHaveBeenCalled();
    controller.dispose();
    expect(lipSync.dispose).toHaveBeenCalledOnce();
  });

  it("cancels a whole-reply speech during lip-sync preparation without starting late audio", async () => {
    const waiting = deferredBoolean();
    const audio = new FakeAudio();
    const createAudio = vi.fn(() => audio);
    const observed = createObservedCallbacks();
    const lipSync: LipSyncOutput = {
      prepare: vi.fn().mockReturnValueOnce(waiting.promise).mockResolvedValue(true),
      start: vi.fn(() => true), stop: vi.fn(), dispose: vi.fn(),
    };
    const controller = new SpeechController(createGateway(), observed.callbacks, lipSync, createAudio, {
      createObjectURL: () => "blob:late", revokeObjectURL: vi.fn(),
    });
    controller.speak("切り替える前の返答");
    await vi.waitFor(() => expect(lipSync.prepare).toHaveBeenCalledOnce());
    controller.stop();
    expect(observed.statuses.at(-1)).toMatchObject({ state: "stopped", action: "none" });
    waiting.resolve(true);
    for (let turn = 0; turn < 8; turn += 1) await Promise.resolve();
    expect(createAudio).not.toHaveBeenCalled();
    expect(lipSync.start).not.toHaveBeenCalled();
    controller.speak("新しい返答");
    await vi.waitFor(() => expect(audio.play).toHaveBeenCalledOnce());
    controller.dispose();
  });

  it("cancels a streaming sentence during lip-sync preparation", async () => {
    const waiting = deferredBoolean();
    const audio = new FakeAudio();
    const createAudio = vi.fn(() => audio);
    const revokeObjectURL = vi.fn();
    const observed = createObservedCallbacks();
    const lipSync: LipSyncOutput = {
      prepare: vi.fn(() => waiting.promise), start: vi.fn(() => true), stop: vi.fn(), dispose: vi.fn(),
    };
    const controller = new SpeechController(createGateway(), observed.callbacks, lipSync, createAudio, {
      createObjectURL: () => "blob:late", revokeObjectURL,
    });
    controller.beginStreaming();
    controller.appendStreamingText("準備中の文です。");
    controller.completeStreaming("準備中の文です。");
    await vi.waitFor(() => expect(lipSync.prepare).toHaveBeenCalledOnce());
    controller.stop();
    waiting.resolve(true);
    for (let turn = 0; turn < 8; turn += 1) await Promise.resolve();
    expect(createAudio).toHaveBeenCalledOnce();
    expect(audio.play).not.toHaveBeenCalled();
    expect(revokeObjectURL).toHaveBeenCalledExactlyOnceWith("blob:late");
    expect(observed.statuses.at(-1)?.state).toBe("stopped");
    controller.dispose();
  });

  it("cancels a streaming replay during lip-sync preparation and permits a later explicit replay", async () => {
    const waiting = deferredBoolean();
    const audios: FakeAudio[] = [];
    const observed = createObservedCallbacks();
    const lipSync: LipSyncOutput = {
      prepare: vi.fn().mockResolvedValueOnce(true).mockReturnValueOnce(waiting.promise).mockResolvedValue(true),
      start: vi.fn(() => true), stop: vi.fn(), dispose: vi.fn(),
    };
    const controller = new SpeechController(createGateway(), observed.callbacks, lipSync, () => {
      const audio = new FakeAudio(); audios.push(audio); return audio;
    }, { createObjectURL: () => "blob:replay", revokeObjectURL: vi.fn() });
    controller.beginStreaming();
    controller.appendStreamingText("再生済みの文です。");
    controller.completeStreaming("再生済みの文です。");
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("playing"));
    audios[0]?.emit("ended");
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("ready"));
    controller.toggle();
    await vi.waitFor(() => expect(lipSync.prepare).toHaveBeenCalledTimes(2));
    controller.stop();
    waiting.resolve(true);
    for (let turn = 0; turn < 8; turn += 1) await Promise.resolve();
    expect(audios).toHaveLength(1);
    expect(observed.statuses.at(-1)).toMatchObject({ state: "stopped", action: "replay" });
    controller.toggle();
    await vi.waitFor(() => expect(audios).toHaveLength(2));
    expect(audios[1]?.play).toHaveBeenCalledOnce();
    controller.dispose();
  });

  it("synthesizes and plays a closed sentence before the final reply arrives", async () => {
    const firstAudio = new FakeAudio(undefined, 1.5);
    const secondAudio = new FakeAudio(undefined, 1.2);
    const audios = [firstAudio, secondAudio];
    const synthesized: string[] = [];
    const observed = createObservedCallbacks();
    const onStarted = vi.fn();
    const controller = new SpeechController(
      createGateway({
        synthesize: async (text) => {
          synthesized.push(text);
          return { audio: new Blob([WAV_BYTES], { type: "audio/wav" }), timing: null };
        },
      }),
      observed.callbacks,
      null,
      () => audios.shift() ?? secondAudio,
      { createObjectURL: () => "blob:stream", revokeObjectURL: vi.fn() },
    );

    controller.beginStreaming(onStarted);
    controller.appendStreamingText("最初の文です");
    expect(synthesized).toEqual([]);
    controller.appendStreamingText("。続き");

    await vi.waitFor(() => expect(firstAudio.play).toHaveBeenCalledOnce());
    expect(synthesized).toEqual(["最初の文です。"]);
    expect(onStarted).toHaveBeenCalledOnce();
    expect(observed.playback).toEqual([]);

    controller.completeStreaming("最初の文です。続き", {
      emotion: "happy",
      intensity: 0.5,
      gesture: "soft_bounce",
      voice_style: "bright",
      cues: [],
    });
    expect(observed.playback[0]).toMatchObject({ type: "started" });
    firstAudio.emit("ended");

    await vi.waitFor(() => expect(secondAudio.play).toHaveBeenCalledOnce());
    expect(synthesized).toEqual(["最初の文です。", "続き"]);
    expect(secondAudio.playbackRate).toBeCloseTo(1.03);
    secondAudio.emit("ended");

    await vi.waitFor(() => expect(observed.statuses.at(-1)?.action).toBe("replay"));
    expect(observed.playback.at(-1)).toEqual({ type: "completed" });
  });

  it("aborts provisional synthesis and discards replay data", async () => {
    let synthesisSignal: AbortSignal | undefined;
    const observed = createObservedCallbacks();
    const controller = new SpeechController(
      createGateway({
        synthesize: async (_text, signal) => {
          synthesisSignal = signal;
          return await new Promise<SpeechSynthesisResult>((_resolve, reject) => {
            signal?.addEventListener("abort", () => reject(signal.reason), { once: true });
          });
        },
      }),
      observed.callbacks,
      null,
      () => new FakeAudio(),
      { createObjectURL: () => "blob:stream", revokeObjectURL: vi.fn() },
    );

    controller.beginStreaming();
    controller.appendStreamingText("破棄する文です。");
    await vi.waitFor(() => expect(synthesisSignal).toBeDefined());

    controller.discard();

    expect(synthesisSignal?.aborted).toBe(true);
    controller.toggle();
    expect(observed.playback).toEqual([]);
  });

  it("withdraws the replay action when a previously committed sound becomes obsolete", async () => {
    const audio = new FakeAudio();
    const synthesize = vi.fn(createGateway().synthesize);
    const observed = createObservedCallbacks();
    const controller = new SpeechController(createGateway({ synthesize }), observed.callbacks, null, () => audio,
      { createObjectURL: () => "blob:stream", revokeObjectURL: vi.fn() });
    controller.beginStreaming();
    controller.appendStreamingText("前の対象です。");
    controller.completeStreaming("前の対象です。");
    await vi.waitFor(() => expect(audio.play).toHaveBeenCalledOnce());
    audio.emit("ended");
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.action).toBe("replay"));
    controller.discard(true);
    expect(observed.statuses.at(-1)).toMatchObject({ state: "stopped", action: "none" });
    controller.toggle();
    expect(synthesize).toHaveBeenCalledOnce();
    expect(audio.play).toHaveBeenCalledOnce();
    controller.dispose();
  });

  it("fails the streaming speech queue without failing the text response", async () => {
    const observed = createObservedCallbacks();
    const controller = new SpeechController(
      createGateway({
        synthesize: async () => {
          throw new SpeechApiError("VOICEVOXを起動してください。", 503, "voicevox_unreachable");
        },
      }),
      observed.callbacks,
      null,
      () => new FakeAudio(),
      { createObjectURL: () => "blob:stream", revokeObjectURL: vi.fn() },
    );

    controller.beginStreaming();
    controller.appendStreamingText("音声だけ失敗します。");

    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("error"));
    expect(observed.statuses.at(-1)?.message).toContain("Text回答はそのまま確認できます");
    expect(observed.warnings).toEqual(["VOICEVOXを起動してください。"]);
    expect(observed.playback.at(-1)).toEqual({ type: "failed" });
  });

  it("keeps the earlier interval playing when lookahead fails and replays the entire committed reply by order", async () => {
    const observed = createObservedCallbacks();
    const audios: FakeAudio[] = [];
    const requested: string[] = [];
    const adjustments: Array<SpeechRateAdjustment | undefined> = [];
    const selected = { percent: 92, source: "approved" } as const;
    let failed = false;
    const raw = "最初の文。途中の文。最後の文。";
    const controller = new SpeechController(createGateway({
      synthesize: async (text, _signal, _voice, _transfer, adjustment) => {
        requested.push(text);
        adjustments.push(adjustment);
        if (text === "途中の文。" && !failed) {
          failed = true;
          throw new SpeechApiError("音声が一時停止しました。", 503);
        }
        return { audio: new Blob([WAV_BYTES]), timing: null };
      },
    }), observed.callbacks, null, () => {
      const audio = new FakeAudio(); audios.push(audio); return audio;
    }, { createObjectURL: () => "blob:ordered", revokeObjectURL: vi.fn() });
    controller.beginStreaming();
    controller.setSpeechCadence(0, selected);
    controller.appendStreamingText(raw);
    controller.setSpeechCadence(0, { percent: 108, source: "current" }); // Too late for this turn.
    controller.completeStreaming(raw);
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("playing"));
    expect(requested).toEqual(["最初の文。", "途中の文。"]);
    expect(audios[0]?.pause).not.toHaveBeenCalled();
    expect(observed.playback.map(({ type }) => type)).toEqual(["started"]);
    audios[0]?.emit("ended");
    await vi.waitFor(() => expect(observed.statuses.at(-1)).toMatchObject({ state: "error", action: "replay" }));
    expect(observed.playback.at(-1)).toEqual({ type: "failed" });
    controller.toggle();
    await vi.waitFor(() => expect(audios[1]?.play).toHaveBeenCalledOnce());
    expect(requested).toEqual(["最初の文。", "途中の文。"]);
    audios[1]?.emit("ended");
    await vi.waitFor(() => expect(audios[2]?.play).toHaveBeenCalledOnce());
    audios[2]?.emit("ended");
    await vi.waitFor(() => expect(audios[3]?.play).toHaveBeenCalledOnce());
    audios[3]?.emit("ended");
    await vi.waitFor(() => expect(observed.statuses.at(-1)).toMatchObject({ state: "ready", action: "replay" }));
    expect(requested).toEqual(["最初の文。", "途中の文。", "途中の文。", "最後の文。"]);
    expect(adjustments).toEqual([selected, selected, selected, selected]);
    expect(observed.playback.map(({ type }) => type)).toEqual(["started", "failed", "started", "completed"]);
    controller.dispose();
  });

  it("after an early failure keeps the validated final text for a manual retry, not the abandoned draft", async () => {
    const requested: string[] = [];
    const audio = new FakeAudio();
    const observed = createObservedCallbacks();
    const controller = new SpeechController(createGateway({
      synthesize: async (text) => {
        requested.push(text);
        if (requested.length === 1) throw new SpeechApiError("VOICEVOXが未接続です。", 503);
        return { audio: new Blob([WAV_BYTES]), timing: null };
      },
    }), observed.callbacks, null, () => audio, { createObjectURL: () => "blob:recovered", revokeObjectURL: vi.fn() });
    controller.beginStreaming();
    controller.appendStreamingText("未確定の文。");
    await vi.waitFor(() => expect(observed.statuses.at(-1)).toMatchObject({ state: "error", action: "none" }));
    controller.completeStreaming("確定した別の文。");
    expect(observed.statuses.at(-1)).toMatchObject({ state: "error", action: "replay" });
    expect(audio.play).not.toHaveBeenCalled();
    controller.toggle();
    await vi.waitFor(() => expect(audio.play).toHaveBeenCalledOnce());
    expect(requested).toEqual(["未確定の文。", "確定した別の文。"]);
    controller.dispose();
  });

  it("isolates health refresh from active media and lets a confirmed legacy reply retry with its original voice", async () => {
    const requested: (VoiceSettings | undefined)[] = [];
    const observed = createObservedCallbacks();
    const audio = new FakeAudio();
    const health = vi.fn(async () => READY_HEALTH);
    const controller = new SpeechController(createGateway({
      getHealth: health,
      synthesize: async (_text, _signal, voice) => {
        requested.push(voice);
        if (requested.length === 1) throw new SpeechApiError("が未接続です。", 503);
        return { audio: new Blob([WAV_BYTES]), timing: null };
      },
    }), observed.callbacks, null, () => audio, { createObjectURL: () => "blob:original", revokeObjectURL: vi.fn() });
    const voice = {speaker_id: 14, speed_scale: 1, pitch_scale: 0, intonation_scale: 1};
    controller.setVoiceSettings(voice);
    controller.speak("確定音声。");
    await vi.waitFor(() => expect(observed.statuses.at(-1)).toMatchObject({ state: "error", action: "replay" }));
    controller.setVoiceSettings({ ...voice, speaker_id: 7 });
    controller.toggle();
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("playing"));
    expect(requested).toEqual([voice, voice]);
    await controller.initialize();
    expect(health).not.toHaveBeenCalled();
    audio.emit("ended");
    expect(observed.playback.at(-1)).toEqual({ type: "completed" });
    await controller.initialize();
    expect(observed.statuses.at(-1)).toMatchObject({ state: "available", action: "replay" });
    controller.dispose();
  });

  it("falls back to the validated full reply when streamed text differs", async () => {
    const provisionalAudio = new FakeAudio();
    const finalAudio = new FakeAudio();
    const audios = [provisionalAudio, finalAudio];
    const synthesized: string[] = [];
    const observed = createObservedCallbacks();
    const controller = new SpeechController(
      createGateway({
        synthesize: async (text) => {
          synthesized.push(text);
          return { audio: new Blob([WAV_BYTES], { type: "audio/wav" }), timing: null };
        },
      }),
      observed.callbacks,
      null,
      () => audios.shift() ?? finalAudio,
      { createObjectURL: () => "blob:stream", revokeObjectURL: vi.fn() },
    );

    controller.beginStreaming();
    controller.appendStreamingText("途中の文です。");
    await vi.waitFor(() => expect(provisionalAudio.play).toHaveBeenCalledOnce());

    controller.completeStreaming("確定した文です。", {
      emotion: "neutral",
      intensity: 0.3,
      gesture: "none",
      voice_style: "neutral",
      cues: [],
    });

    await vi.waitFor(() => expect(finalAudio.play).toHaveBeenCalledOnce());
    expect(provisionalAudio.pause).toHaveBeenCalled();
    expect(synthesized).toEqual(["途中の文です。", "確定した文です。"]);
    expect(observed.warnings.at(-1)).toContain("途中表示と確定した本文が一致しなかった");
  });
});

describe("speech duration", () => {
  it("uses media duration when available and a bounded Japanese-text estimate otherwise", () => {
    expect(resolveSpeechDurationMs(4, "短文", 2)).toBe(2000);
    expect(resolveSpeechDurationMs(Number.NaN, "短文", 2, 4000)).toBe(2000);
    expect(resolveSpeechDurationMs(Number.NaN, "こんにちは。", 1)).toBe(1000);
    expect(resolveSpeechDurationMs(9999, "長文", 1)).toBe(300_000);
  });

  it("scales phrase boundaries to the actual playback rate", async () => {
    const timing: SpeechTiming = {
      durationMs: 4000,
      phraseBoundariesMs: [1200, 2600],
      visemes: [{ viseme: "a", startMs: 100, durationMs: 300 }],
    };
    const audio = new FakeAudio(undefined, Number.NaN);
    const observed = createObservedCallbacks();
    const controller = new SpeechController(
      createGateway({
        synthesize: async () => ({ audio: new Blob([WAV_BYTES], { type: "audio/wav" }), timing }),
      }),
      observed.callbacks,
      null,
      () => audio,
      { createObjectURL: () => "blob:test", revokeObjectURL: vi.fn() },
    );

    controller.speak("境界テスト", {
      emotion: "happy",
      intensity: 0.5,
      gesture: "soft_bounce",
      voice_style: "bright",
      cues: [],
    });
    await vi.waitFor(() => expect(observed.statuses.at(-1)?.state).toBe("playing"));
    expect(observed.playback[0]).toEqual({
      type: "started",
      durationMs: 3883,
      phraseBoundariesMs: [1165, 2524],
    });
  });
});

describe("playback-bound semantic intervals", () => {
  const direction = { intent: "celebrate", intensity: .55, delivery: "animated" } as const;
  const cue = (segment_index: number, text: string) => ({ type: "stage_cue", segment_index, text, direction } as const);

  it("keeps tempo quiet for neutral cues and bounds adjustments by intent and strength", () => {
    expect(getSegmentPlaybackRate(direction, null)).toBeCloseTo(1.04);
    expect(getSegmentPlaybackRate({ intent: "empathy", intensity: .275, delivery: "animated" }, null)).toBeCloseTo(.9775);
    expect(getSegmentPlaybackRate({ intent: "reflection", intensity: .3, delivery: "steady" }, null)).toBeLessThan(1);
    expect(getSegmentPlaybackRate({ intent: "neutral", intensity: .55, delivery: "animated" }, null)).toBe(1);
    expect(getSegmentPlaybackRate({ intent: "celebrate", intensity: Number.NaN }, null)).toBe(1);
  });

  function setupStage(audios: FakeAudio[]) {
    const observed = createObservedCallbacks();
    const events: SpeechStageIntervalEvent[] = [];
    const speech = new SpeechController(createGateway(), {
      ...observed.callbacks, onStageInterval: (event) => events.push(event),
    }, null, () => audios.shift() ?? new FakeAudio(), { createObjectURL: () => "blob:stage", revokeObjectURL: vi.fn() });
    return { speech, events, observed };
  }

  it("matches exact text/ordinal, does not accept late metadata, and replays the validated association", async () => {
    const first = new FakeAudio(undefined, .67);
    const second = new FakeAudio();
    const third = new FakeAudio();
    const replay = new FakeAudio(undefined, .67);
    const { speech, events, observed } = setupStage([first, second, third, replay]);
    speech.beginStreaming();
    speech.appendStreamingCue(cue(0, "動作がつく文。"));
    speech.appendStreamingCue(cue(1, "一致しない文。"));
    speech.appendStreamingText("動作が");
    expect(events).toEqual([]);
    speech.appendStreamingText("つく文。実際に話す文。残り。");
    speech.appendStreamingCue(cue(2, "残り。"));
    expect(speech.hasStreamingStageCues).toBe(true);
    const scaledDuration = Math.round(670 / 1.04);
    await vi.waitFor(() => expect(events).toEqual([
      { type: "started", id: 1, direction, durationMs: scaledDuration, segmentIndex: 0, replay: false,
        clock: { nowMs: expect.any(Function), phraseBoundariesMs: [] } },
    ]));
    expect(first.playbackRate).toBeCloseTo(1.04);
    first.currentTime = .52;
    const opening = events[0];
    expect(opening?.type === "started" && opening.clock.nowMs()).toBeCloseTo(500);
    speech.completeStreaming("動作がつく文。実際に話す文。残り。", {
      emotion: "gentle", intensity: 1, gesture: "none", voice_style: "gentle", cues: [],
    });
    expect(observed.playback[0]).toMatchObject({ type: "started", intervalCues: true });
    first.emit("ended");
    await vi.waitFor(() => expect(events.at(-1)).toMatchObject({ type: "started", id: 2, direction: null }));
    expect(second.playbackRate).toBe(1); // A mismatched cue and the late whole-turn plan are not retroactive.
    expect(events[1]).toEqual({ type: "ended", id: 1, reason: "completed" });
    second.emit("ended");
    await vi.waitFor(() => expect(events.at(-1)).toMatchObject({ type: "started", id: 3, direction: null }));
    third.emit("ended");
    speech.toggle();
    await vi.waitFor(() => expect(events.at(-1)).toEqual({
      type: "started", id: 4, direction, durationMs: scaledDuration, segmentIndex: 0, replay: true,
      clock: { nowMs: expect.any(Function), phraseBoundariesMs: [] },
    }));
    expect(replay.playbackRate).toBeCloseTo(first.playbackRate);
    speech.dispose();
  });

  it("never schedules acting for a play delayed past stop, and ends active intervals exactly once", async () => {
    let resolvePlay!: () => void;
    const waitingPlay = new Promise<void>((resolve) => { resolvePlay = resolve; });
    const abortedAudio = new FakeAudio(() => waitingPlay);
    const playingAudio = new FakeAudio();
    const { speech, events } = setupStage([abortedAudio, playingAudio]);
    speech.beginStreaming();
    speech.appendStreamingCue(cue(0, "前の音声。"));
    speech.appendStreamingText("前の音声。");
    await vi.waitFor(() => expect(abortedAudio.play).toHaveBeenCalledOnce());
    speech.stop();
    resolvePlay();
    speech.beginStreaming();
    speech.appendStreamingCue(cue(0, "今の音声。"));
    speech.appendStreamingText("今の音声。");
    await vi.waitFor(() => expect(events).toHaveLength(1));
    expect(events[0]).toMatchObject({ type: "started", id: 1, direction });
    speech.discard();
    playingAudio.emit("ended");
    playingAudio.emit("error");
    expect(events).toHaveLength(2);
    expect(events[1]).toEqual({ type: "ended", id: 1, reason: "stopped" });
  });

  it("does not act on malformed interval metadata or carry it across the corrected reply", async () => {
    const first = new FakeAudio();
    const corrected = new FakeAudio();
    const { speech, events } = setupStage([first, corrected]);
    speech.beginStreaming();
    speech.appendStreamingCue({ ...cue(0, "暫定本文。"), direction: { ...direction, intensity: .9 } });
    speech.appendStreamingText("暫定本文。");
    await vi.waitFor(() => expect(events[0]).toMatchObject({ type: "started", direction: null }));
    expect(speech.hasStreamingStageCues).toBe(false);
    speech.completeStreaming("修正された本文。");
    await vi.waitFor(() => expect(corrected.play).toHaveBeenCalledOnce());
    expect(events).toHaveLength(2);
    expect(events[1]).toEqual({ type: "ended", id: 1, reason: "stopped" });
    speech.dispose();
  });

  it("keeps replay audio but drops old cues if the live reply had not committed before interruption", async () => {
    const { speech, events } = setupStage([new FakeAudio(), new FakeAudio()]);
    speech.beginStreaming();
    speech.appendStreamingCue(cue(0, "確定前の音声。"));
    speech.appendStreamingText("確定前の音声。");
    await vi.waitFor(() => expect(events[0]).toMatchObject({ type: "started", direction }));
    speech.stop();
    speech.toggle();
    await vi.waitFor(() => expect(events.at(-1)).toMatchObject({ type: "started", replay: true, direction: null }));
    speech.dispose();
  });
});
