import {
  MAX_SPEECH_STAGE_INTENSITY, STAGE_DELIVERIES, STAGE_FOCUSES, STAGE_INTENTS,
  type StagePerformanceDirection, type StagePreferences,
} from "../vrm/stagecraftTypes";
import { DIALOGUE_PURPOSES, type DialoguePurpose } from "./types";
import type { SpeechRateAdjustment } from "../speech/types";

export const ADAPTATION_AXES = ["wave", "motion", "frequency", "expression", "backchannel", "gaze", "detail"] as const;
export type AdaptationAxis = (typeof ADAPTATION_AXES)[number];
export type Level = "less" | "normal" | "more";
export type PolicySource = "default" | "approved" | "current" | "conflict";
export type AdaptivePolicy = Readonly<Record<AdaptationAxis, Level>> & {
  readonly scene: DialoguePurpose;
  readonly sources: Readonly<Partial<Record<AdaptationAxis, PolicySource>>>;
};

export interface StageDirection extends StagePerformanceDirection {
  readonly scene: DialoguePurpose;
  readonly policy: AdaptivePolicy | null;
}

export interface SpeechStageCue {
  readonly type: "stage_cue";
  readonly segment_index: number;
  readonly text: string;
  readonly direction: StagePerformanceDirection;
}

const MAX_SPEECH_STAGE_CUES = 3;
const MAX_SPEECH_STAGE_TEXT_LENGTH = 110;
export const MAX_SPEECH_GAP_MS = 360;

export function isSpeechGapMs(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value > 0 && value <= MAX_SPEECH_GAP_MS;
}

export function parseSpeechRateAdjustment(percent: unknown, source: unknown): SpeechRateAdjustment | null {
  return (percent === 92 || percent === 108) && (source === "current" || source === "approved")
    ? { percent, source } : null;
}

export const SCENE_LABELS: Readonly<Record<DialoguePurpose, string>> = {
  general: "普段", casual: "雑談", consultation: "相談", learning: "学習", development: "開発",
};
export const AXIS_LABELS: Readonly<Record<AdaptationAxis, string>> = {
  wave: "手振り", motion: "動き", frequency: "動きの頻度", expression: "表情", backchannel: "相づち",
  gaze: "視線", detail: "説明の詳しさ",
};
export const LEVEL_LABELS: Readonly<Record<Level, string>> = { less: "控えめ", normal: "通常", more: "豊かに" };
const LEVELS = Object.keys(LEVEL_LABELS);
const SOURCES = ["default", "approved", "current", "conflict"];

export function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

export function parseAdaptivePolicy(value: unknown): AdaptivePolicy | null {
  const policy = record(value);
  const source = record(policy?.["sources"]);
  const scene = DIALOGUE_PURPOSES.find((candidate) => candidate === policy?.["scene"]);
  if (!policy || !source || !scene || !ADAPTATION_AXES.every((axis) => {
    const level = policy[axis];
    return typeof level === "string" && LEVELS.includes(level);
  })) return null;
  const sources = Object.fromEntries(ADAPTATION_AXES.filter((axis) => {
    const item = source[axis];
    return typeof item === "string" && SOURCES.includes(item);
  })
    .map((axis) => [axis, source[axis]]));
  const levels = Object.fromEntries(ADAPTATION_AXES.map((axis) => [axis, policy[axis]]));
  return { ...levels, scene, sources } as AdaptivePolicy;
}

export function parseStageDirection(value: unknown): StageDirection | null {
  const data = record(value);
  const scene = DIALOGUE_PURPOSES.find((candidate) => candidate === data?.["scene"]);
  const direction = parseStagePerformanceDirection(value);
  if (!data || !scene || !direction) return null;
  return { ...direction, scene, policy: parseAdaptivePolicy(data["policy"]) };
}

export function parseStagePerformanceDirection(value: unknown): StagePerformanceDirection | null {
  const data = record(value);
  if (!data) return null;
  const intent = STAGE_INTENTS.find((candidate) => candidate === data["intent"]);
  if (!intent
      || typeof data["intensity"] !== "number" || !Number.isFinite(data["intensity"])
      || data["intensity"] < 0 || data["intensity"] > 0.72) return null;
  const delivery = STAGE_DELIVERIES.find((candidate) => candidate === data["delivery"]);
  const focus = STAGE_FOCUSES.find((candidate) => candidate === data["focus"]);
  // Defaulted Pydantic fields may be serialized as null; this is equivalent
  // to omission. Unknown non-null choices are never applied.
  if ((data["delivery"] != null && delivery === undefined) ||
      (data["focus"] != null && focus === undefined)) return null;
  return {
    intent, intensity: data["intensity"],
    ...(delivery === undefined ? {} : { delivery }),
    ...(focus === undefined ? {} : { focus }),
  };
}

export function parseSpeechStageCue(value: unknown): SpeechStageCue | null {
  const data = record(value);
  if (!data || data["type"] !== "stage_cue" || typeof data["segment_index"] !== "number"
      || !Number.isInteger(data["segment_index"]) || data["segment_index"] < 0
      || data["segment_index"] >= MAX_SPEECH_STAGE_CUES || typeof data["text"] !== "string"
      || data["text"].length < 1 || data["text"].length > MAX_SPEECH_STAGE_TEXT_LENGTH * 2
      || Array.from(data["text"]).length > MAX_SPEECH_STAGE_TEXT_LENGTH
      || data["text"] !== data["text"].trim()) return null;
  const direction = parseStagePerformanceDirection(data["direction"]);
  if (!direction || direction.intensity > MAX_SPEECH_STAGE_INTENSITY) return null;
  return { type: "stage_cue", segment_index: data["segment_index"], text: data["text"], direction };
}

export function stageFactors(policy: AdaptivePolicy | undefined | null): StagePreferences {
  if (!policy) return {};
  const scale = (level: Level, less = 0.74, more = 1.18) => (level === "less" ? less : level === "more" ? more : 1);
  return {
    movement: scale(policy.motion),
    frequency: scale(policy.frequency, 0.58),
    expression: scale(policy.expression),
    attention: scale(policy.gaze, 0.63),
    backchannel: scale(policy.backchannel, 0.56),
  };
}

export function policyWave(policy: AdaptivePolicy | undefined | null, fallback: number): number {
  const source = policy?.sources.wave;
  if (!policy || !source || source === "default") return fallback;
  return policy.wave === "less" ? 0.72 : policy.wave === "more" ? 1.2 : 1;
}
