import type { PerformancePlan } from "../types/character";
import { isSpeechGapMs, parseSpeechRateAdjustment, parseSpeechStageCue, type SpeechStageCue } from "../dialogue/AdaptiveStage";
import type { StagePerformanceDirection } from "../vrm/stagecraftTypes";
import { SpeechCoordinationError, type CoreSpeechCoordinator, type SpeechLeaseTurn } from "./CoreSpeechCoordinator";
import { getSegmentPlaybackRate, isAutoplayBlocked, resolveSpeechDurationMs } from "./SpeechPlayback";
import { SpeechApiError } from "./SpeechClient";
import type {
  AudioFactory,
  LipSyncOutput,
  ObjectUrlApi,
  SpeechAudio,
  SpeechCallbacks,
  SpeechGateway,
  SpeechStageIntervalEnd,
} from "./SpeechController";
import { StreamingSpeechSegmenter } from "./StreamingSpeechSegmenter";
import type { SpeechRateAdjustment, SpeechStatus, SpeechTiming, VoiceSettings } from "./types";
import type { SpeechPipelinePhase, SpeechTransferPhase } from "./pipelineTiming";

interface SpeechSegment {
  readonly index: number;
  readonly text: string;
  readonly direction: StagePerformanceDirection | null;
  readonly playbackRate: number;
}

interface PreparedSpeechSegment extends SpeechSegment {
  readonly audio: Blob;
  readonly timing: SpeechTiming | null;
  readonly ratePercent?: number;
}

interface StreamingSpeechSession {
  readonly voice: VoiceSettings | undefined;
  readonly operationId: number;
  readonly segmenter: StreamingSpeechSegmenter;
  readonly startedAt: number;
  readonly stageCues: Map<number, SpeechStageCue>;
  readonly segments: SpeechSegment[];
  receivedText: string;
  finalText: string | null;
  performance: PerformancePlan | null;
  onStarted: (() => void) | null;
  synthesisTail: Promise<void>;
  playbackTail: Promise<void>;
  scheduledSegments: number;
  playedSegments: number;
  playedCharacters: number;
  gapMs: number;
  rateAdjustment: SpeechRateAdjustment | undefined;
  lastSegmentEndedAt: number | null;
  mediaSegment: number | null;
  mediaPlaying: boolean;
  finalized: boolean;
  failed: boolean;
  synthesisHalted: boolean;
  playbackStarted: boolean;
  timelineStarted: boolean;
  hasStageCues: boolean;
}

export type StreamingSpeechCompletion =
  | { readonly handled: true }
  | { readonly handled: false; readonly voice: VoiceSettings | undefined; readonly onStarted?: () => void;
      readonly rateAdjustment?: SpeechRateAdjustment };

type SynthesisOutcome = { readonly prepared: PreparedSpeechSegment } | { readonly error: unknown } | null;
type CommittedReplay = {
  readonly voice: VoiceSettings | undefined;
  readonly segments: readonly SpeechSegment[];
  readonly gapMs: number;
  readonly rateAdjustment: SpeechRateAdjustment | undefined;
};
type PendingCommit = Pick<CommittedReplay, "voice" | "gapMs" | "rateAdjustment"> & { readonly status: SpeechStatus };
const MAX_CADENCE_GAPS = 3;

function applySegmentTempo(audio: SpeechAudio, rate: number): void {
  if ("preservesPitch" in audio) audio.preservesPitch = true;
  audio.playbackRate = rate;
}

export class StreamingSpeechQueue {
  private operationId = 0;
  private requestController: AbortController | null = null;
  private audio: SpeechAudio | null = null;
  private audioUrl: string | null = null;
  private removeMediaReadyListener: (() => void) | null = null;
  private activePlaybackResolve: (() => void) | null = null;
  private activeGap: { timer: ReturnType<typeof setTimeout>; resolve: () => void } | null = null;
  private activeStageInterval: number | null = null;
  private stageSequence = 0;
  private replayOperationId: number | null = null;
  private session: StreamingSpeechSession | null = null;
  private replaySegments: PreparedSpeechSegment[] = [];
  private committedReplay: CommittedReplay | null = null;
  private pendingCommit: PendingCommit | null = null;
  private latestText = "";
  private disposed = false;
  private playbackLease: SpeechLeaseTurn | null = null;

  public constructor(
    private readonly gateway: SpeechGateway,
    private readonly callbacks: SpeechCallbacks,
    private readonly lipSync: LipSyncOutput | null,
    private readonly createAudio: AudioFactory,
    private readonly objectUrls: ObjectUrlApi,
    private readonly coordinator?: CoreSpeechCoordinator,
  ) {}

  public begin(onStarted?: () => void, voice?: VoiceSettings): void {
    this.discard();
    const operationId = ++this.operationId;
    this.session = {
      voice: voice ? { ...voice } : undefined,
      operationId,
      segmenter: new StreamingSpeechSegmenter(),
      startedAt: performance.now(),
      stageCues: new Map(),
      segments: [],
      receivedText: "",
      finalText: null,
      performance: null,
      onStarted: onStarted ?? null,
      synthesisTail: Promise.resolve(),
      playbackTail: Promise.resolve(),
      scheduledSegments: 0,
      playedSegments: 0,
      playedCharacters: 0,
      gapMs: 0,
      rateAdjustment: undefined,
      lastSegmentEndedAt: null,
      mediaSegment: null,
      mediaPlaying: false,
      finalized: false,
      failed: false,
      synthesisHalted: false,
      playbackStarted: false,
      timelineStarted: false,
      hasStageCues: false,
    };
    this.setStatus("generating", "最初の文を待っています。", "stop");
  }

  public append(delta: string): void {
    const session = this.session;
    if (!session || !this.isCurrent(session) || session.finalized || session.failed || !delta) return;
    if (!session.receivedText) this.report(session, "first_text");
    session.receivedText += delta;
    for (const segment of session.segmenter.push(delta)) this.queueSegment(session, segment);
  }

  public setSpeechCadence(gapMs: number, adjustment?: SpeechRateAdjustment): void {
    const session = this.session;
    const rate = parseSpeechRateAdjustment(adjustment?.percent, adjustment?.source);
    if (!session || !this.isCurrent(session) || session.finalized || session.receivedText ||
      (!isSpeechGapMs(gapMs) && !(gapMs === 0 && rate))) return;
    session.gapMs = gapMs;
    session.rateAdjustment = rate ?? undefined;
  }

  public appendCue(value: SpeechStageCue): void {
    const session = this.session;
    if (!session || !this.isCurrent(session) || session.finalized || session.failed) return;
    const cue = parseSpeechStageCue(value);
    // A signal must precede synthesis of its bound segment; it cannot be
    // reassigned after a mismatch or applied to an interval that already ran.
    if (!cue || cue.segment_index < session.scheduledSegments || session.stageCues.has(cue.segment_index)) return;
    session.stageCues.set(cue.segment_index, cue);
    this.report(session, "stage_cue_received", cue.segment_index);
  }

  public get hasStageCues(): boolean {
    return this.session?.hasStageCues ?? false;
  }

  public get busy(): boolean {
    return this.session !== null || this.replayOperationId !== null;
  }

  public get replayable(): boolean {
    return this.hasReplay;
  }

  public complete(finalText: string, performancePlan?: PerformancePlan): StreamingSpeechCompletion {
    const session = this.session;
    if (!session || !this.isCurrent(session) || session.failed) {
      const pending = this.pendingCommit;
      if (pending && !this.disposed) {
        this.pendingCommit = null;
        // Never continue a provisional replay across confirmation. A manual
        // replay can now read exactly the confirmed response from the start.
        if (this.cancelActive(false)) this.callbacks.onPlaybackChange({ type: "stopped" });
        const segmenter = new StreamingSpeechSegmenter();
        const segments = [...segmenter.push(finalText), ...segmenter.complete()]
          .map((text, index) => ({
            index, text, direction: null, playbackRate: getSegmentPlaybackRate(null, performancePlan ?? null),
          }));
        this.rememberCommittedReplay(finalText, pending.voice, segments, pending.gapMs, pending.rateAdjustment);
        const message = pending.status.state === "error" && pending.status.action === "none" && segments.length
          ? `${pending.status.message}「もう一度再生」で試し直せます。` : pending.status.message;
        this.setStatus(pending.status.state, message,
          segments.length ? "replay" : "none", pending.status.reason);
      }
      return { handled: true };
    }
    if (session.receivedText !== finalText) {
      const onStarted = session.onStarted ?? undefined;
      this.callbacks.onWarning(
        "途中表示と確定した本文が一致しなかったため、先行音声を破棄して確定本文を再生成します。",
      );
      this.discard();
      return {
        handled: false, voice: session.voice, ...(onStarted ? { onStarted } : {}),
        ...(session.rateAdjustment ? { rateAdjustment: session.rateAdjustment } : {}),
      };
    }

    session.finalized = true;
    session.finalText = finalText;
    session.performance = performancePlan ?? null;
    for (const segment of session.segmenter.complete()) this.queueSegment(session, segment);
    this.rememberCommittedReplay(finalText, session.voice, session.segments, session.gapMs, session.rateAdjustment);
    session.stageCues.clear();
    if (session.mediaPlaying) this.emitTimelineStarted(session);
    this.maybeFinish(session);
    return { handled: true };
  }

  public toggle(): boolean {
    if (this.stop(true)) return true;
    if (this.disposed || !this.hasReplay) return false;
    const operationId = ++this.operationId;
    // Replay also has asynchronous gaps before any Audio element exists.
    this.replayOperationId = operationId;
    void this.playReplay(operationId).catch((error: unknown) => {
      if (this.isOperationCurrent(operationId)) this.replayFailed(this.publicMessage(error));
    }).finally(() => {
      if (this.replayOperationId === operationId) {
        this.replayOperationId = null;
        this.releaseLease();
      }
    });
    return true;
  }

  public stop(announce: boolean): boolean {
    const state: SpeechStatus = {
      state: "stopped", message: "音声を停止しました。", action: this.hasReplay ? "replay" : "none",
    };
    return this.cancelActive(announce, "stopped", state);
  }

  public discard(): void {
    this.cancelActive(false);
    this.replaySegments = [];
    this.committedReplay = null;
    this.pendingCommit = null;
    this.latestText = "";
  }

  public dispose(): void {
    this.disposed = true;
    this.discard();
  }

  private queueSegment(session: StreamingSpeechSession, text: string): void {
    if (!text || !this.isCurrent(session) || session.failed) return;
    const index = session.scheduledSegments++;
    this.report(session, "segment_ready", index);
    const cue = session.stageCues.get(index);
    session.stageCues.delete(index);
    const direction = cue?.text === text ? cue.direction : null;
    if (direction) {
      session.hasStageCues = true;
      this.report(session, "stage_cue_bound", index);
    }
    // Stabilize delivery at the same text boundary as the cue, not at WAV completion;
    // CPU/network speed and a later final plan cannot change the rendered phrase.
    const segment: SpeechSegment = { index, text, direction, playbackRate: getSegmentPlaybackRate(direction, session.performance) };
    session.segments.push(segment);
    const synthesis = session.synthesisTail.then(async (): Promise<SynthesisOutcome> => {
      if (!this.isCurrent(session) || session.failed || session.synthesisHalted) return null;
      const controller = new AbortController();
      this.requestController = controller;
      this.report(session, "synthesis_started", index);
      try {
        const onTransfer = this.callbacks.onPipelineTiming ? (phase: SpeechTransferPhase) => {
          if (!controller.signal.aborted && this.isCurrent(session)) this.report(session, phase, index);
        } : undefined;
        const result = await (session.rateAdjustment
          ? this.gateway.synthesize(text, controller.signal, session.voice, onTransfer, session.rateAdjustment)
          : onTransfer ? this.gateway.synthesize(text, controller.signal, session.voice, onTransfer)
            : this.gateway.synthesize(text, controller.signal, session.voice));
        if (!this.isCurrent(session) || controller.signal.aborted) return null;
        this.report(session, "synthesis_ready", index);
        const prepared = {
          ...segment, audio: result.audio, timing: result.timing,
          ...(result.ratePercent === undefined ? {} : { ratePercent: result.ratePercent }),
        };
        this.replaySegments.push(prepared);
        return { prepared };
      } catch (error: unknown) {
        if (!this.isCurrent(session) || controller.signal.aborted) return null;
        // A lookahead failure belongs to its own position, not the sentence
        // currently playing. Don't prefetch further against a failing engine.
        session.synthesisHalted = true;
        return { error };
      } finally {
        if (this.requestController === controller) this.requestController = null;
      }
    });
    session.synthesisTail = synthesis.then(() => undefined);
    const playback = session.playbackTail.then(async () => {
      const outcome = await synthesis;
      if (!outcome || !this.isCurrent(session) || session.failed) return;
      if ("error" in outcome) this.fail(session, outcome.error, index);
      else await this.playSegment(session, outcome.prepared);
    });
    session.playbackTail = playback.catch((error: unknown) => {
      if (this.isCurrent(session) && !session.failed) this.fail(session, error, index);
    });
  }

  private async playSegment(session: StreamingSpeechSession, segment: PreparedSpeechSegment): Promise<void> {
    // Let the media element preload while PCM envelope analysis runs.
    // Playback still waits for Lip Sync and cadence under the current operation ID.
    const url = this.objectUrls.createObjectURL(segment.audio);
    this.audioUrl = url;
    const audio = this.createAudio(url);
    this.audio = audio;
    session.mediaSegment = segment.index;
    this.report(session, "media_created", segment.index);
    this.observeDecodedMedia(session, audio, segment.index);
    const lipsReady = await this.prepareLipSync(segment.audio, segment.timing, session.operationId);
    if (!this.isCurrent(session) || session.failed || this.audio !== audio) return;
    if (lipsReady) this.report(session, "lip_sync_ready", segment.index);
    const cadenceStartedAt = performance.now();
    const gap = this.waitForCadence(session.gapMs, session.lastSegmentEndedAt, segment.index);
    let cadenceWaitMs: number | undefined;
    if (gap) {
      this.report(session, "cadence_wait_started", segment.index, cadenceStartedAt);
      await gap;
      if (!this.isCurrent(session) || session.failed || this.audio !== audio) return;
      const waited = Math.round(performance.now() - cadenceStartedAt);
      if (waited > 0 && waited <= 2000) cadenceWaitMs = waited;
      this.report(session, "cadence_wait_completed", segment.index);
    }

    applySegmentTempo(audio, segment.playbackRate);

    await new Promise<void>((resolve) => {
      let settled = false;
      const settle = (failed: boolean): void => {
        if (settled) return;
        settled = true;
        if (this.activePlaybackResolve === cancelPlayback) this.activePlaybackResolve = null;
        if (!this.isCurrent(session) || this.audio !== audio) {
          resolve();
          return;
        }
        const endedAt = performance.now();
        session.mediaPlaying = false;
        this.cleanupAudio(failed ? "failed" : "completed");
        if (failed) {
          this.fail(session, new Error("audio_playback_failed"), segment.index);
        } else {
          this.report(session, "play_completed", segment.index, endedAt);
          session.mediaSegment = null;
          session.playedSegments += 1;
          session.playedCharacters += segment.text.length;
          session.lastSegmentEndedAt = endedAt;
          this.maybeFinish(session);
          if (this.isCurrent(session) && !session.finalized) {
            this.setStatus("generating", "続きの文を待っています。", "stop");
          } else if (this.isCurrent(session) && !this.replaySegments.some((item) => item.index === session.playedSegments)) {
            this.setStatus("generating", "次の文の音声を待っています。", "stop");
          }
        }
        resolve();
      };
      const cancelPlayback = (): void => {
        if (settled) return;
        settled = true;
        resolve();
      };
      this.activePlaybackResolve = cancelPlayback;
      audio.addEventListener("ended", () => settle(false), { once: true });
      audio.addEventListener("error", () => settle(true), { once: true });

      this.report(session, "play_requested", segment.index);
      void this.playWithLease(audio, session.operationId).then(
        () => {
          if (!this.isCurrent(session) || this.audio !== audio) {
            audio.pause();
            settle(false);
            return;
          }
          const startedAt = performance.now();
          session.mediaPlaying = true;
          this.report(session, "play_started", segment.index, startedAt, audio.playbackRate, segment.ratePercent, cadenceWaitMs);
          if (!session.playbackStarted) {
            session.playbackStarted = true;
            const onStarted = session.onStarted;
            session.onStarted = null;
            onStarted?.();
            this.callbacks.onLatency?.(Math.max(0, Math.round(performance.now() - session.startedAt)));
          }
          if (session.finalized) this.emitTimelineStarted(session);
          const lipSyncLabel = segment.timing?.visemes.length ? "（VOICEVOX母音同期）" : "";
          this.setStatus("playing", `音声を順番に再生しています${lipSyncLabel}。`, "stop");
          this.lipSync?.start(audio);
          if (this.isCurrent(session) && this.audio === audio) this.startStageInterval(segment, audio, false, cadenceWaitMs);
        },
        (error: unknown) => {
          if (!this.isCurrent(session)) {
            settle(false);
            return;
          }
          if (error instanceof SpeechCoordinationError) {
            this.fail(session, error, segment.index);
            settle(false);
            return;
          }
          if (!isAutoplayBlocked(error)) {
            settle(true);
            return;
          }
          session.failed = true;
          const state: SpeechStatus = {
            state: "ready", message: "自動再生できませんでした。再生ボタンを押してください。",
            action: "replay", reason: "autoplay-blocked",
          };
          this.cancelActive(false, "failed", state);
          this.setStatus(state.state, state.message, state.action, state.reason);
          this.callbacks.onPlaybackChange({ type: "failed" });
          settle(false);
        },
      );
    });
  }

  private emitTimelineStarted(session: StreamingSpeechSession): void {
    if (session.timelineStarted || !session.finalized || !session.finalText) return;
    session.timelineStarted = true;
    const remainingText = session.finalText.slice(Math.min(session.playedCharacters, session.finalText.length));
    this.callbacks.onPlaybackChange({
      type: "started",
      durationMs: resolveSpeechDurationMs(
        Number.NaN,
        remainingText || session.finalText,
        1,
      ),
      phraseBoundariesMs: [],
      ...(session.hasStageCues ? { intervalCues: true } : {}),
    });
  }

  private maybeFinish(session: StreamingSpeechSession): void {
    if (
      !this.isCurrent(session) ||
      session.failed ||
      !session.finalized ||
      this.audio ||
      session.playedSegments < session.scheduledSegments
    ) {
      return;
    }
    this.session = null;
    this.releaseLease();
    const timingLabel = this.replaySegments.some((segment) => segment.timing?.visemes.length)
      ? "（VOICEVOX母音同期）"
      : "";
    this.setStatus("ready", `音声の再生が完了しました${timingLabel}。`, "replay");
    if (session.playbackStarted) this.callbacks.onPlaybackChange({ type: "completed" });
  }

  private fail(session: StreamingSpeechSession, error: unknown, index?: number): void {
    if (session.failed || !this.isCurrent(session)) return;
    session.failed = true;
    if (index !== undefined) session.mediaSegment = index;
    const message = this.publicMessage(error);
    const completedText = this.hasReplay;
    const state: SpeechStatus = {
      state: "error",
      message: `${message} Text回答はそのまま確認できます。${completedText ? "「もう一度再生」で試し直せます。" : ""}`,
      action: completedText ? "replay" : "none",
      ...(error instanceof SpeechCoordinationError && error.reason ? { reason: error.reason } : {}),
    };
    this.cancelActive(false, "failed", state);
    this.setStatus(state.state, state.message, state.action, state.reason);
    this.callbacks.onPlaybackChange({ type: "failed" });
    if (!(error instanceof SpeechCoordinationError)) this.callbacks.onWarning(message);
  }

  private async playReplay(operationId: number): Promise<void> {
    const recipe = this.committedReplay;
    const segments = recipe?.segments ?? [...this.replaySegments];
    const voice = recipe?.voice;
    const cache = new Map(this.replaySegments.map((segment) => [segment.index, segment]));
    if (!segments.length || !this.isOperationCurrent(operationId)) return;
    let started = false;
    let lastEndedAt: number | null = null;
    for (const spec of segments) {
      if (!this.isOperationCurrent(operationId)) return;
      let segment = cache.get(spec.index);
      if (!segment || segment.text !== spec.text) {
        this.setStatus("generating", "読み上げに必要な音声を準備しています。", "stop");
        const request = new AbortController();
        this.requestController = request;
        try {
          const result = await (recipe?.rateAdjustment
            ? this.gateway.synthesize(spec.text, request.signal, voice, undefined, recipe.rateAdjustment)
            : this.gateway.synthesize(spec.text, request.signal, voice));
          if (!this.isOperationCurrent(operationId) || request.signal.aborted) return;
          segment = {
            ...spec, audio: result.audio, timing: result.timing,
            ...(result.ratePercent === undefined ? {} : { ratePercent: result.ratePercent }),
          };
          const index = this.replaySegments.findIndex((item) => item.index === spec.index);
          if (index < 0) this.replaySegments.push(segment);
          else this.replaySegments[index] = segment;
        } finally {
          if (this.requestController === request) this.requestController = null;
        }
      }
      const playable: PreparedSpeechSegment = { ...segment, ...spec };
      await this.prepareLipSync(segment.audio, segment.timing, operationId);
      if (!this.isOperationCurrent(operationId)) return;
      const gap = this.waitForCadence(recipe?.gapMs ?? 0, lastEndedAt, spec.index);
      if (gap) {
        await gap;
        if (!this.isOperationCurrent(operationId)) return;
      }
      const completed = await this.playReplaySegment(playable, operationId, () => {
        if (started) return;
        started = true;
        this.callbacks.onPlaybackChange({
          type: "started",
          durationMs: resolveSpeechDurationMs(
            Number.NaN,
            this.latestText,
            1,
          ),
          phraseBoundariesMs: [],
          ...(segments.some((item) => item.direction) ? { intervalCues: true } : {}),
        });
      });
      if (!completed) return;
      lastEndedAt = performance.now();
    }
    if (!this.isOperationCurrent(operationId)) return;
    this.setStatus("ready", "音声の再生が完了しました。", "replay");
    if (started) this.callbacks.onPlaybackChange({ type: "completed" });
  }

  private async playReplaySegment(
    segment: PreparedSpeechSegment,
    operationId: number,
    onStarted: () => void,
  ): Promise<boolean> {
    const url = this.objectUrls.createObjectURL(segment.audio);
    const audio = this.createAudio(url);
    applySegmentTempo(audio, segment.playbackRate);
    this.audioUrl = url;
    this.audio = audio;
    return await new Promise<boolean>((resolve) => {
      let settled = false;
      const settle = (reason: SpeechStageIntervalEnd): void => {
        if (settled) return;
        settled = true;
        if (this.activePlaybackResolve === cancelPlayback) this.activePlaybackResolve = null;
        if (this.audio === audio) this.cleanupAudio(reason);
        resolve(reason === "completed");
      };
      const cancelPlayback = (): void => {
        // The owning cancellation pauses and releases the Audio element.
        if (settled) return;
        settled = true;
        resolve(false);
      };
      this.activePlaybackResolve = cancelPlayback;
      audio.addEventListener("ended", () => settle("completed"), { once: true });
      audio.addEventListener("error", () => {
        if (!settled && this.isOperationCurrent(operationId) && this.audio === audio) this.replayFailed();
        settle("failed");
      }, { once: true });
      void this.playWithLease(audio, operationId).then(
        () => {
          if (!this.isOperationCurrent(operationId) || this.audio !== audio) {
            audio.pause();
            settle("stopped");
            return;
          }
          onStarted();
          this.setStatus("playing", "音声を再生しています。", "stop");
          this.lipSync?.start(audio);
          if (this.isOperationCurrent(operationId) && this.audio === audio) this.startStageInterval(segment, audio, true);
        },
        (error: unknown) => {
          if (!settled && this.isOperationCurrent(operationId) && this.audio === audio) {
            this.replayFailed(error instanceof SpeechCoordinationError ? error.message : undefined,
              !(error instanceof SpeechCoordinationError), error instanceof SpeechCoordinationError ? error.reason : undefined);
          }
          settle("failed");
        },
      );
    });
  }

  private replayFailed(message = "音声を再生できませんでした。ブラウザの音声設定を確認してください。", warn = true,
    reason?: SpeechStatus["reason"]): void {
    this.setStatus("error", `${message} 「もう一度再生」で試し直せます。`, "replay", reason);
    this.callbacks.onPlaybackChange({ type: "failed" });
    if (warn) this.callbacks.onWarning(message);
  }

  private cancelActive(announce: boolean, reason: SpeechStageIntervalEnd = "stopped", state?: SpeechStatus): boolean {
    const wasActive =
      this.requestController !== null ||
      this.audio !== null ||
      this.session !== null ||
      this.replayOperationId !== null ||
      this.activePlaybackResolve !== null;
    if (!wasActive) return false;
    if (this.session) this.report(this.session, reason === "failed" ? "failed" : "stopped", this.session.mediaSegment);
    this.operationId += 1;
    this.replayOperationId = null;
    if (this.session && !this.session.finalized) {
      // Preserve the existing option to replay synthesized audio, but don't
      // resurrect a stage proposal from an interrupted, uncommitted reply.
      this.replaySegments = this.replaySegments.map((segment) => ({ ...segment, direction: null, playbackRate: 1 }));
      if (state) this.pendingCommit = {
        voice: this.session.voice, gapMs: this.session.gapMs, rateAdjustment: this.session.rateAdjustment, status: state,
      };
    }
    this.session?.segmenter.discard();
    this.session = null;
    const gap = this.activeGap;
    this.activeGap = null;
    if (gap) {
      clearTimeout(gap.timer);
      gap.resolve();
    }
    this.requestController?.abort();
    this.requestController = null;
    const resolvePlayback = this.activePlaybackResolve;
    this.activePlaybackResolve = null;
    resolvePlayback?.();
    this.audio?.pause();
    if (this.audio) this.audio.currentTime = 0;
    this.cleanupAudio(reason);
    this.releaseLease();
    if (announce && state && !this.disposed) {
      this.setStatus(state.state, state.message, state.action, state.reason);
      this.callbacks.onPlaybackChange({ type: "stopped" });
    }
    return true;
  }

  private get hasReplay(): boolean {
    return Boolean(this.committedReplay?.segments.length || this.replaySegments.length);
  }

  private waitForCadence(gapMs: number, previousEndedAt: number | null, segmentIndex: number): Promise<void> | null {
    if (!gapMs || previousEndedAt === null || segmentIndex > MAX_CADENCE_GAPS) return null;
    // Count naturally elapsed synthesis/decoder time toward the gap; never delay the initial phrase.
    const remaining = Math.ceil(gapMs - (performance.now() - previousEndedAt));
    if (remaining <= 0) return null;
    return new Promise<void>((resolve) => {
      const timer = setTimeout(() => {
        this.activeGap = null;
        resolve();
      }, remaining);
      this.activeGap = { timer, resolve };
    });
  }

  private observeDecodedMedia(session: StreamingSpeechSession, audio: SpeechAudio, index: number): void {
    if (!this.callbacks.onPipelineTiming || typeof HTMLMediaElement === "undefined" ||
        !(audio instanceof HTMLMediaElement)) return;
    const ready = (): void => {
      if (this.isCurrent(session) && this.audio === audio) this.report(session, "media_ready", index);
    };
    // HAVE_CURRENT_DATA: the current frame is available; it need not have played.
    if (audio.readyState >= 2) ready();
    else {
      audio.addEventListener("loadeddata", ready, { once: true });
      this.removeMediaReadyListener = () => audio.removeEventListener("loadeddata", ready);
    }
  }

  private report(
    session: StreamingSpeechSession, phase: SpeechPipelinePhase, segmentIndex: number | null = null,
    now = performance.now(), playbackRate?: number, synthesisRatePercent?: number, cadenceWaitMs?: number,
  ): void {
    const listener = this.callbacks.onPipelineTiming;
    if (!listener) return;
    const previous = session.lastSegmentEndedAt;
    try {
      listener({
        phase, segmentIndex, operationId: session.operationId, atMs: Math.max(0, Math.round(now - session.startedAt)),
        ...(phase === "play_started" && previous !== null ? { gapMs: Math.max(0, Math.round(now - previous)) } : {}),
        ...(playbackRate !== undefined ? { playbackRate } : {}),
        ...(synthesisRatePercent === undefined ? {} : { synthesisRatePercent }),
        ...(cadenceWaitMs === undefined ? {} : { cadenceWaitMs }),
      });
    } catch { /* Diagnostics must not interrupt audio. */ }
  }

  private rememberCommittedReplay(
    text: string, voice: VoiceSettings | undefined, segments: readonly SpeechSegment[], gapMs: number,
    rateAdjustment?: SpeechRateAdjustment,
  ): void {
    this.latestText = text;
    this.committedReplay = { voice, segments: [...segments], gapMs, rateAdjustment };
    this.replaySegments = this.replaySegments.filter((cached) => segments[cached.index]?.text === cached.text);
  }

  private startStageInterval(segment: PreparedSpeechSegment, audio: SpeechAudio, replay: boolean, cadenceWaitMs?: number): void {
    if (!this.callbacks.onStageInterval) return;
    const id = ++this.stageSequence;
    this.activeStageInterval = id;
    const playbackRate = audio.playbackRate;
    const durationMs = intervalDurationMs(segment, audio);
    this.callbacks.onStageInterval({
      type: "started", id, segmentIndex: segment.index, direction: segment.direction, replay,
      durationMs,
      ...(!replay && segment.ratePercent !== undefined ? { synthesisRatePercent: segment.ratePercent } : {}),
      ...(!replay && cadenceWaitMs !== undefined ? { cadenceWaitMs } : {}),
      clock: {
        nowMs: () => (audio.currentTime * 1000) / playbackRate,
        phraseBoundariesMs: (segment.timing?.phraseBoundariesMs ?? [])
          .map((boundary) => Math.round(boundary / playbackRate))
          .filter((boundary) => boundary > 0 && boundary < durationMs),
      },
    });
  }

  private cleanupAudio(reason: SpeechStageIntervalEnd): void {
    this.removeMediaReadyListener?.();
    this.removeMediaReadyListener = null;
    this.lipSync?.stop();
    if (this.audio) this.playbackLease?.endClip(this.audio);
    this.audio = null;
    if (this.audioUrl) this.objectUrls.revokeObjectURL(this.audioUrl);
    this.audioUrl = null;
    const id = this.activeStageInterval;
    this.activeStageInterval = null;
    if (id !== null) this.callbacks.onStageInterval?.({ type: "ended", id, reason });
  }

  private playWithLease(audio: SpeechAudio, operationId: number): Promise<void> {
    if (!this.coordinator) return audio.play();
    this.playbackLease ??= this.coordinator.turn("manual", (error) => {
      if (!this.isOperationCurrent(operationId)) return;
      if (this.session) this.fail(this.session, error, this.session.mediaSegment ?? undefined);
      else if (this.replayOperationId === operationId) {
        this.cancelActive(false, "failed");
        this.replayFailed(error.message, false);
      }
    });
    return this.playbackLease.play(audio);
  }

  private releaseLease(): void {
    this.playbackLease?.close();
    this.playbackLease = null;
  }

  private async prepareLipSync(
    audio: Blob,
    timing: SpeechTiming | null,
    operationId: number,
  ): Promise<boolean> {
    if (!this.lipSync) return false;
    try {
      const ready = await this.lipSync.prepare(audio, timing);
      if (this.isOperationCurrent(operationId) && !ready) {
        this.callbacks.onWarning("WAV振幅を解析できないため、Lip Syncなしで再生します。");
      }
      return ready;
    } catch {
      if (this.isOperationCurrent(operationId)) {
        this.callbacks.onWarning("Lip Syncの準備に失敗したため、音声だけ再生します。");
      }
      return false;
    }
  }

  private isCurrent(session: StreamingSpeechSession): boolean {
    return this.session === session && this.isOperationCurrent(session.operationId);
  }

  private isOperationCurrent(operationId: number): boolean {
    return !this.disposed && operationId === this.operationId;
  }

  private setStatus(
    state: SpeechStatus["state"], message: string, action: SpeechStatus["action"], reason?: SpeechStatus["reason"],
  ): void {
    if (!this.disposed) this.callbacks.onStatusChange({ state, message, action, ...(reason ? { reason } : {}) });
  }

  private publicMessage(error: unknown): string {
    if (error instanceof SpeechCoordinationError) return error.message;
    if (error instanceof SpeechApiError) {
      return error.requestId ? `${error.message}（Request ID: ${error.requestId}）` : error.message;
    }
    if (error instanceof Error && error.message === "audio_playback_failed") {
      return "音声の再生中にエラーが発生しました。";
    }
    return "音声処理で予期しないエラーが発生しました。";
  }
}


function intervalDurationMs(segment: PreparedSpeechSegment, audio: SpeechAudio): number {
  const measured = Number.isFinite(audio.duration) && audio.duration > 0
    ? audio.duration * 1000 : segment.timing?.durationMs;
  return measured && Number.isFinite(measured) && measured > 0
    ? Math.max(1, Math.round(measured / audio.playbackRate))
    : resolveSpeechDurationMs(Number.NaN, segment.text, audio.playbackRate);
}
