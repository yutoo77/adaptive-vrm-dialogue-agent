export const STAGE_INTENTS = [
  "neutral", "greeting", "celebrate", "surprise", "reflection", "empathy",
  "serious", "agreement", "explanation", "curiosity", "humor",
] as const;
export type StageIntent = (typeof STAGE_INTENTS)[number];

export const STAGE_DELIVERIES = ["steady", "warm", "subdued", "animated"] as const;
export type StageDelivery = (typeof STAGE_DELIVERIES)[number];
export const STAGE_FOCUSES = ["partner", "shared", "reflective"] as const;
export type StageFocus = (typeof STAGE_FOCUSES)[number];

export interface StageDeliveryCue {
  readonly delivery?: StageDelivery;
  readonly focus?: StageFocus;
}

export interface StagePerformanceDirection extends StageDeliveryCue {
  readonly intent: StageIntent;
  readonly intensity: number;
}

export const MAX_SPEECH_STAGE_INTENSITY = .55;

/** A local audio-element clock, never supplied by the model. Units are playback milliseconds. */
export interface StageSpeechClock {
  readonly nowMs: () => number;
  readonly phraseBoundariesMs: readonly number[];
}

export const STAGE_MOTIONS = [
  "wave", "welcome", "delight", "surprise", "ponder", "puzzle", "reassure",
  "listen", "nod", "explain", "contrast", "lean", "aside", "focus", "idleShift",
] as const;
export type StageMotionName = (typeof STAGE_MOTIONS)[number];

export const STAGE_MOTION_LABELS: Readonly<Record<StageMotionName, string>> = {
  wave: "手を振る", welcome: "挨拶", delight: "喜ぶ", surprise: "軽く驚く",
  ponder: "考える", puzzle: "首をかしげる", reassure: "寄り添う", listen: "真剣に聞く",
  nod: "うなずく", explain: "説明する", contrast: "二つを比べる", lean: "身を乗り出す",
  aside: "視線を外して戻す", focus: "共有対象を見る", idleShift: "待機中に姿勢を変える",
};

/** Dimensionless factors. Missing, unknown, and non-finite values fall back to 1. */
export interface StagePreferences {
  readonly movement?: number;
  readonly frequency?: number;
  readonly expression?: number;
  readonly attention?: number;
  readonly backchannel?: number;
}
