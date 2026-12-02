import type { PerformancePlan, VoiceStyle } from "../types/character";
import { MAX_SPEECH_STAGE_INTENSITY, type StagePerformanceDirection } from "../vrm/stagecraftTypes";

const MAX_SPEECH_DURATION_MS = 300_000;

export function isAutoplayBlocked(error: unknown): boolean {
  return error instanceof Error && error.name === "NotAllowedError";
}

export function getVoicePlaybackRate(performance: PerformancePlan | null): number {
  if (!performance) return 1;
  const targetRates: Readonly<Record<VoiceStyle, number>> = {
    neutral: 1,
    warm: 0.98,
    bright: 1.06,
    gentle: 0.93,
    serious: 0.96,
  };
  return 1 + (targetRates[performance.voice_style] - 1) * performance.intensity;
}

/** Meaning changes the pace slightly, not the selected voice or its synthesis settings. */
export function getSegmentPlaybackRate(
  direction: StagePerformanceDirection | null, fallback: PerformancePlan | null,
): number {
  if (!direction) return getVoicePlaybackRate(fallback);
  const strength = Math.max(0, Math.min(1, direction.intensity / MAX_SPEECH_STAGE_INTENSITY));
  if (!Number.isFinite(strength) || direction.intent === "neutral") return 1;
  const difference = direction.intent === "serious" || direction.intent === "empathy" ? -.045
    : direction.intent === "reflection" || direction.delivery === "subdued" ? -.03
      : direction.intent === "celebrate" || direction.intent === "surprise" ? .04
        : direction.delivery === "animated" ? .025 : 0;
  return 1 + strength * difference;
}

export function resolveSpeechDurationMs(
  mediaDurationSeconds: number,
  text: string,
  playbackRate: number,
  metadataDurationMs: number | null = null,
): number {
  const safeRate = Number.isFinite(playbackRate) && playbackRate > 0 ? playbackRate : 1;
  if (Number.isFinite(mediaDurationSeconds) && mediaDurationSeconds > 0) {
    return Math.round(
      Math.max(800, Math.min(MAX_SPEECH_DURATION_MS, (mediaDurationSeconds * 1000) / safeRate)),
    );
  }
  if (metadataDurationMs !== null && Number.isFinite(metadataDurationMs) && metadataDurationMs > 0) {
    return Math.round(
      Math.max(800, Math.min(MAX_SPEECH_DURATION_MS, metadataDurationMs / safeRate)),
    );
  }
  const punctuationPauses = (text.match(/[。！？!?、，,]/g) ?? []).length * 120;
  return Math.round(
    Math.max(1_000, Math.min(MAX_SPEECH_DURATION_MS, (text.length * 115 + punctuationPauses) / safeRate)),
  );
}
