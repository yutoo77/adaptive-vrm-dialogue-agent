import type { PerformancePlan } from "../types/character";
import type { SpeechStageCue } from "../dialogue/AdaptiveStage";
import type { StagePerformanceDirection, StageSpeechClock } from "../vrm/stagecraftTypes";
import { SpeechCoordinationError, type CoreSpeechCoordinator, type CoreSpeechKind, type SpeechLeaseTurn } from "./CoreSpeechCoordinator";
import { getVoicePlaybackRate, isAutoplayBlocked, resolveSpeechDurationMs } from "./SpeechPlayback";
import { SpeechApiError } from "./SpeechClient";
import { StreamingSpeechQueue } from "./StreamingSpeechQueue";
import type { SpeechHealth, SpeechRateAdjustment, SpeechStatus, SpeechSynthesisResult, SpeechTiming, VoiceSettings } from "./types";
import { copyVoiceSettings } from "./voicePreferences";
import type { SpeechPipelineTiming, SpeechTransferPhase } from "./pipelineTiming";

export { getVoicePlaybackRate, resolveSpeechDurationMs } from "./SpeechPlayback";

export interface SpeechGateway {
  readonly getHealth: (signal?: AbortSignal) => Promise<SpeechHealth>;
  readonly synthesize: (
    text: string, signal?: AbortSignal, voice?: VoiceSettings, observeTransfer?: (phase: SpeechTransferPhase) => void,
    rateAdjustment?: SpeechRateAdjustment,
  ) => Promise<SpeechSynthesisResult>;
}

export interface SpeechAudio {
  currentTime: number;
  playbackRate: number;
  readonly duration: number;
  readonly play: () => Promise<void>;
  readonly pause: () => void;
  readonly addEventListener: (
    type: "ended" | "error",
    listener: () => void,
    options?: AddEventListenerOptions,
  ) => void;
}

export interface SpeechCallbacks {
  readonly onStatusChange: (status: SpeechStatus) => void;
  readonly onPlaybackChange: (event: SpeechPlaybackEvent) => void;
  readonly onWarning: (message: string) => void;
  readonly onLatency?: (latencyMs: number) => void;
  readonly onStageInterval?: (event: SpeechStageIntervalEvent) => void;
  readonly onPipelineTiming?: ((event: SpeechPipelineTiming) => void) | undefined;
}

export type SpeechPlaybackEvent =
  | { readonly type: "started"; readonly durationMs: number; readonly phraseBoundariesMs: readonly number[];
      readonly intervalCues?: true }
  | { readonly type: "completed" | "stopped" | "failed" };

export type SpeechStageIntervalEnd = "completed" | "stopped" | "failed";
export type SpeechStageIntervalEvent =
  | { readonly type: "started"; readonly id: number; readonly direction: StagePerformanceDirection | null;
      readonly durationMs: number; readonly segmentIndex: number; readonly replay: boolean; readonly clock: StageSpeechClock;
      readonly synthesisRatePercent?: number; readonly cadenceWaitMs?: number }
  | { readonly type: "ended"; readonly id: number; readonly reason: SpeechStageIntervalEnd };

export interface LipSyncOutput {
  readonly prepare: (audio: Blob, timing: SpeechTiming | null) => Promise<boolean>;
  readonly start: (audio: SpeechAudio) => boolean;
  readonly stop: () => void;
  readonly dispose: () => void;
}

export type AudioFactory = (url: string) => SpeechAudio;

export interface ObjectUrlApi {
  readonly createObjectURL: (blob: Blob) => string;
  readonly revokeObjectURL: (url: string) => void;
}

/** Coordinates health, legacy whole-reply speech, and the independent streaming queue. */
export class SpeechController {
  private operationId = 0;
  private requestController: AbortController | null = null;
  private healthController: AbortController | null = null;
  private audio: SpeechAudio | null = null;
  private audioUrl: string | null = null;
  private latestAudio: Blob | null = null;
  private latestTiming: SpeechTiming | null = null;
  private latestText = "";
  private latestPerformance: PerformancePlan | null = null;
  private latestOnStarted: (() => void) | null = null;
  private latestVoice: VoiceSettings | undefined;
  private latestRateAdjustment: SpeechRateAdjustment | undefined;
  private readonly streamingQueue: StreamingSpeechQueue;
  private disposed = false;
  private voiceSettings: VoiceSettings | undefined;
  private playbackLease: SpeechLeaseTurn | null = null;

  public constructor(
    private readonly gateway: SpeechGateway,
    private readonly callbacks: SpeechCallbacks,
    private readonly lipSync: LipSyncOutput | null = null,
    private readonly createAudio: AudioFactory = (url) => {
      const audio = new Audio();
      audio.preload = "auto";
      audio.src = url;
      return audio;
    },
    private readonly objectUrls: ObjectUrlApi = URL,
    private readonly coordinator?: CoreSpeechCoordinator,
    private readonly leaseKind: CoreSpeechKind = "manual",
    private readonly allowed?: () => boolean,
  ) {
    this.streamingQueue = new StreamingSpeechQueue(
      gateway,
      callbacks,
      lipSync,
      createAudio,
      objectUrls,
      coordinator,
    );
  }

  public async initialize(): Promise<void> {
    if (this.disposed || this.requestController || this.audio || this.streamingQueue.busy) return;
    this.cancelHealth();
    const controller = new AbortController();
    this.healthController = controller;
    this.setStatus("checking", "VOICEVOXへの接続を確認しています。", "none");
    try {
      const health = await this.gateway.getHealth(controller.signal);
      if (this.healthController !== controller) return;
      const action = this.latestText || this.streamingQueue.replayable ? "replay" : "none";
      if (health.status === "ready") {
        const version = health.engine_version ? ` v${health.engine_version}` : "";
        const speaker = health.credit ?? `VOICEVOX / 話者ID ${health.speaker_id}`;
        const style = health.style_name ? ` / ${health.style_name}` : "";
        this.setStatus("available", `${speaker}${style}${version} / ID ${health.speaker_id}`, action);
      } else {
        this.setStatus("unavailable", health.message, action);
      }
    } catch (error: unknown) {
      if (this.healthController !== controller) return;
      this.setStatus("unavailable", this.publicMessage(error), this.latestText || this.streamingQueue.replayable ? "replay" : "none");
    } finally {
      if (this.healthController === controller) this.healthController = null;
    }
  }

  public setVoiceSettings(voice: VoiceSettings | undefined): void {
    this.voiceSettings = voice ? copyVoiceSettings(voice) : undefined;
  }

  public setSpeechCadence(gapMs: number, adjustment?: SpeechRateAdjustment): void {
    this.streamingQueue.setSpeechCadence(gapMs, adjustment);
  }

  public speak(
    text: string, performancePlan?: PerformancePlan, onStarted?: () => void,
    authorizePlayback?: (signal: AbortSignal) => Promise<boolean>,
    rateAdjustment?: SpeechRateAdjustment,
  ): void {
    this.speakWithVoice(text, performancePlan, onStarted, this.voiceSettings, authorizePlayback, rateAdjustment);
  }

  private speakWithVoice(
    text: string, performancePlan: PerformancePlan | undefined,
    onStarted: (() => void) | undefined, voice: VoiceSettings | undefined,
    authorizePlayback?: (signal: AbortSignal) => Promise<boolean>,
    rateAdjustment?: SpeechRateAdjustment,
  ): void {
    if (this.disposed) return;
    this.cancelHealth();
    this.streamingQueue.discard();
    this.cancelLegacy(false);
    this.latestAudio = null;
    this.latestTiming = null;
    this.latestText = text;
    this.latestVoice = voice;
    this.latestRateAdjustment = rateAdjustment;
    this.latestPerformance = performancePlan ?? null;
    this.latestOnStarted = onStarted ?? null;
    const operationId = ++this.operationId;
    const controller = new AbortController();
    const startedAt = performance.now();
    this.requestController = controller;
    this.setStatus("generating", "VOICEVOXで音声を生成しています。", "stop");
    void this.generateAndPlay(text, operationId, controller, startedAt, voice, authorizePlayback, rateAdjustment);
  }

  public beginStreaming(onStarted?: () => void): void {
    if (this.disposed) return;
    this.cancelHealth();
    this.cancelLegacy(false);
    this.latestAudio = null;
    this.latestTiming = null;
    this.latestText = "";
    this.latestVoice = undefined;
    this.latestRateAdjustment = undefined;
    this.latestPerformance = null;
    this.latestOnStarted = null;
    this.streamingQueue.begin(onStarted, this.voiceSettings);
  }

  public appendStreamingText(delta: string): void {
    this.streamingQueue.append(delta);
  }

  public appendStreamingCue(cue: SpeechStageCue): void {
    this.streamingQueue.appendCue(cue);
  }

  public get hasStreamingStageCues(): boolean {
    return this.streamingQueue.hasStageCues;
  }

  public completeStreaming(finalText: string, performancePlan?: PerformancePlan): void {
    const completion = this.streamingQueue.complete(finalText, performancePlan);
    if (!completion.handled) this.speakWithVoice(
      finalText, performancePlan, completion.onStarted, completion.voice, undefined, completion.rateAdjustment,
    );
  }

  public toggle(): void {
    if (this.disposed) return;
    this.cancelHealth();
    if (this.cancelLegacy(true)) return;
    if (this.streamingQueue.toggle()) return;
    if (!this.latestAudio) {
      if (this.latestText) this.speakWithVoice(
        this.latestText, this.latestPerformance ?? undefined, undefined, this.latestVoice, undefined, this.latestRateAdjustment,
      );
      return;
    }
    const operationId = ++this.operationId;
    void this.playLatest(operationId, false);
  }

  public stop(): void {
    if (!this.cancelLegacy(true)) this.streamingQueue.stop(true);
  }

  public discard(announce = false): void {
    const hadOutput = Boolean(this.latestText || this.streamingQueue.replayable || this.streamingQueue.busy);
    this.cancelHealth();
    this.cancelLegacy(false);
    this.streamingQueue.discard();
    this.latestAudio = null;
    this.latestTiming = null;
    this.latestText = "";
    this.latestVoice = undefined;
    this.latestRateAdjustment = undefined;
    this.latestPerformance = null;
    this.latestOnStarted = null;
    if (announce && hadOutput && !this.disposed) {
      this.setStatus("stopped", "音声を停止しました。", "none");
      this.callbacks.onPlaybackChange({ type: "stopped" });
    }
  }

  public dispose(): void {
    this.disposed = true;
    this.cancelHealth();
    this.cancelLegacy(false);
    this.streamingQueue.dispose();
    this.lipSync?.dispose();
    this.latestAudio = null;
    this.latestTiming = null;
    this.latestText = "";
    this.latestVoice = undefined;
    this.latestRateAdjustment = undefined;
    this.latestPerformance = null;
    this.latestOnStarted = null;
  }

  private async generateAndPlay(
    text: string,
    operationId: number,
    controller: AbortController,
    startedAt: number,
    voice: VoiceSettings | undefined,
    authorizePlayback?: (signal: AbortSignal) => Promise<boolean>,
    rateAdjustment?: SpeechRateAdjustment,
  ): Promise<void> {
    try {
      const synthesis = await (rateAdjustment
        ? this.gateway.synthesize(text, controller.signal, voice, undefined, rateAdjustment)
        : this.gateway.synthesize(text, controller.signal, voice));
      if (!this.isCurrent(operationId)) return;
      // Keep this operation cancellable while the WAV is being prepared for lip sync.
      await this.prepareLipSync(synthesis.audio, synthesis.timing, operationId);
      if (!this.isCurrent(operationId)) return;
      if (authorizePlayback) {
        const authorized = await authorizePlayback(controller.signal).catch(() => false);
        if (!this.isCurrent(operationId)) return;
        if (!authorized) {
          this.requestController = null;
          this.latestText = "";
          this.latestOnStarted = null;
          this.lipSync?.stop();
          this.setStatus("ready", "再生を見送りました。", "none");
          return;
        }
      }
      this.requestController = null;
      this.latestAudio = synthesis.audio;
      this.latestTiming = synthesis.timing;
      this.callbacks.onLatency?.(Math.max(0, Math.round(performance.now() - startedAt)));
      await this.playLatest(operationId, true);
    } catch (error: unknown) {
      if (!this.isCurrent(operationId) || controller.signal.aborted) return;
      this.requestController = null;
      const message = this.publicMessage(error);
      this.setStatus("error", `${message} Text回答はそのまま確認できます。「もう一度再生」で試し直せます。`, "replay");
      this.callbacks.onPlaybackChange({ type: "failed" });
      this.callbacks.onWarning(message);
    }
  }

  private async playLatest(operationId: number, automatic: boolean): Promise<void> {
    const blob = this.latestAudio;
    if (!blob || !this.isCurrent(operationId)) return;
    const url = this.objectUrls.createObjectURL(blob);
    const audio = this.createAudio(url);
    audio.playbackRate = getVoicePlaybackRate(this.latestPerformance);
    this.audioUrl = url;
    this.audio = audio;

    audio.addEventListener("ended", () => {
      if (this.audio === audio) this.finishPlayback(operationId, false);
    }, { once: true });
    audio.addEventListener("error", () => {
      if (this.audio === audio) this.finishPlayback(operationId, true);
    }, { once: true });
    try {
      const lease = this.coordinator?.turn(this.leaseKind,
        (error) => this.playbackFailed(operationId, audio, automatic, error), this.allowed);
      this.playbackLease = lease ?? null;
      await (lease ? lease.play(audio) : audio.play());
      if (!this.isCurrent(operationId) || this.audio !== audio) {
        audio.pause();
        return;
      }
      if (automatic) {
        const onStarted = this.latestOnStarted;
        this.latestOnStarted = null;
        onStarted?.();
      }
      const lipSyncLabel = this.latestTiming?.visemes.length ? "（VOICEVOX母音同期）" : "";
      this.setStatus("playing", `音声を再生しています${lipSyncLabel}。`, "stop");
      this.lipSync?.start(audio);
      const playbackRate = audio.playbackRate;
      const durationMs = resolveSpeechDurationMs(
        audio.duration,
        this.latestText,
        playbackRate,
        this.latestTiming?.durationMs ?? null,
      );
      this.callbacks.onPlaybackChange({
        type: "started",
        durationMs,
        phraseBoundariesMs: (this.latestTiming?.phraseBoundariesMs ?? [])
          .map((boundary) => Math.round(boundary / playbackRate))
          .filter((boundary) => boundary > 0 && boundary < durationMs),
      });
    } catch (error: unknown) {
      this.playbackFailed(operationId, audio, automatic, error);
    }
  }

  private playbackFailed(operationId: number, audio: SpeechAudio, automatic: boolean, error: unknown): void {
    if (!this.isCurrent(operationId) || this.audio !== audio) return;
    this.cleanupAudio();
    const blocked = automatic && isAutoplayBlocked(error);
    const message = error instanceof SpeechCoordinationError ? error.message : blocked
      ? "自動再生できませんでした。再生ボタンを押してください。"
      : "音声を再生できませんでした。ブラウザの音声設定を確認してください。";
    this.setStatus(blocked ? "ready" : "error", message, "replay", blocked ? "autoplay-blocked"
      : error instanceof SpeechCoordinationError ? error.reason : undefined);
    this.callbacks.onPlaybackChange({ type: "failed" });
    if (!blocked && !(error instanceof SpeechCoordinationError)) this.callbacks.onWarning(message);
  }

  private finishPlayback(operationId: number, failed: boolean): void {
    if (!this.isCurrent(operationId)) return;
    this.cleanupAudio();
    if (failed) {
      const message = "音声の再生中にエラーが発生しました。";
      this.setStatus("error", message, "replay");
      this.callbacks.onWarning(message);
    } else {
      const timingLabel = this.latestTiming?.visemes.length ? "（VOICEVOX母音同期）" : "";
      this.setStatus("ready", `音声の再生が完了しました${timingLabel}。`, "replay");
    }
    this.callbacks.onPlaybackChange({ type: failed ? "failed" : "completed" });
  }

  private cancelLegacy(announce: boolean): boolean {
    const wasActive = this.requestController !== null || this.audio !== null;
    if (!wasActive) return false;
    this.operationId += 1;
    this.requestController?.abort();
    this.requestController = null;
    this.latestOnStarted = null;
    this.audio?.pause();
    if (this.audio) this.audio.currentTime = 0;
    this.cleanupAudio();
    if (announce && !this.disposed) {
      if (!this.latestAudio) {
        this.latestText = "";
        this.latestVoice = undefined;
        this.latestPerformance = null;
      }
      this.setStatus("stopped", "音声を停止しました。", this.latestAudio ? "replay" : "none");
      this.callbacks.onPlaybackChange({ type: "stopped" });
    }
    return true;
  }

  private cancelHealth(): void {
    const controller = this.healthController;
    this.healthController = null;
    controller?.abort();
  }

  private cleanupAudio(): void {
    this.playbackLease?.close();
    this.playbackLease = null;
    this.lipSync?.stop();
    this.audio = null;
    if (this.audioUrl) this.objectUrls.revokeObjectURL(this.audioUrl);
    this.audioUrl = null;
  }

  private async prepareLipSync(
    audio: Blob,
    timing: SpeechTiming | null,
    operationId: number,
  ): Promise<void> {
    if (!this.lipSync) return;
    try {
      const ready = await this.lipSync.prepare(audio, timing);
      if (this.isCurrent(operationId) && !ready) {
        this.callbacks.onWarning("WAV振幅を解析できないため、Lip Syncなしで再生します。");
      }
    } catch {
      if (this.isCurrent(operationId)) {
        this.callbacks.onWarning("Lip Syncの準備に失敗したため、音声だけ再生します。");
      }
    }
  }

  private isCurrent(operationId: number): boolean {
    return !this.disposed && operationId === this.operationId;
  }

  private setStatus(
    state: SpeechStatus["state"], message: string, action: SpeechStatus["action"], reason?: SpeechStatus["reason"],
  ): void {
    if (!this.disposed) this.callbacks.onStatusChange({ state, message, action, ...(reason ? { reason } : {}) });
  }

  private publicMessage(error: unknown): string {
    if (error instanceof SpeechApiError) {
      return error.requestId ? `${error.message}（Request ID: ${error.requestId}）` : error.message;
    }
    return "音声処理で予期しないエラーが発生しました。";
  }
}
