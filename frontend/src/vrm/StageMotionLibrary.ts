import type { ExpressiveMotionFrame } from "./ExpressiveMotionController";
import type { StageMotionName } from "./stagecraftTypes";

export const STAGE_CHANNELS = [
  "chestPitch", "chestYaw", "chestRoll", "headPitch", "headYaw", "headRoll",
  "leftUpperPitch", "leftUpperYaw", "leftUpperRoll", "rightUpperPitch", "rightUpperYaw", "rightUpperRoll",
  "leftLowerPitch", "leftLowerYaw", "leftLowerRoll", "rightLowerPitch", "rightLowerYaw", "rightLowerRoll",
  "leftHandPitch", "leftHandRoll", "rightHandPitch", "rightHandRoll",
] as const;
type Channel = (typeof STAGE_CHANNELS)[number];
type Pose = Partial<Record<Channel, number>>;
type Key = readonly [seconds: number, degrees: Pose];
type Face = "happy" | "relaxed" | "surprised";
type Card = {
  readonly keys: readonly Key[];
  readonly face?: Face;
  readonly facePeak?: number;
  /** Expression envelopes need not peak with the wrist. */
  readonly faceWindow?: readonly [attack: number, holdUntil: number];
};

// Authored local poses in degrees; omitted axes return to rest per key. The only
// rig writer remains CharacterController. No clip has expression or bone powers.
const CARDS: Readonly<Record<Exclude<StageMotionName, "wave">, Card>> = {
  welcome: { face: "happy", facePeak: .30, faceWindow: [.28, .64], keys: [
    [0, {}], [.27, { chestPitch: 9, headPitch: 8, rightUpperYaw: 8, rightLowerRoll: -112, rightHandPitch: 12 }],
    [.55, { chestPitch: 7, headPitch: 6, rightUpperYaw: 10, rightLowerRoll: -124, rightHandPitch: 12 }],
    [1.16, {}],
  ] },
  delight: { face: "happy", facePeak: .62, faceWindow: [.33, .68], keys: [
    [0, {}],
    [.16, {
      chestPitch: -2, chestRoll: 1, headPitch: -4,
      rightUpperYaw: 5, rightUpperRoll: 2, rightLowerRoll: -29, leftLowerRoll: 12,
    }],
    [.46, {
      chestPitch: 9, chestRoll: -3, headPitch: -4, headRoll: -5,
      rightUpperYaw: 10, leftUpperYaw: -6, rightUpperRoll: -3, leftUpperRoll: 4,
      rightLowerRoll: -120, leftLowerRoll: 84, rightHandPitch: 17, leftHandPitch: -11,
      rightHandRoll: -4, leftHandRoll: 5,
    }],
    [.72, { chestPitch: 8, chestRoll: -2, headPitch: -2, headRoll: -4,
      rightUpperYaw: 9, leftUpperYaw: -6, rightLowerRoll: -112, leftLowerRoll: 104,
      rightHandPitch: 23, leftHandPitch: -19, rightHandRoll: -5, leftHandRoll: 7,
    }],
    [1.04, { chestPitch: 3, headRoll: -1, rightLowerRoll: -48, leftLowerRoll: 62 }],
    [1.48, {}],
  ] },
  surprise: { face: "surprised", facePeak: .55, faceWindow: [.17, .27], keys: [
    [0, {}], [.15, {
      chestPitch: -10, headPitch: 4, rightUpperYaw: 8, leftUpperYaw: -5,
      rightUpperRoll: -5, leftUpperRoll: 3, rightLowerRoll: -73, leftLowerRoll: 49,
      rightHandPitch: 8, leftHandPitch: -6,
    }],
    [.33, { chestPitch: -8, headPitch: 2, headRoll: 4, rightUpperYaw: 10, leftUpperYaw: -6,
      rightLowerRoll: -122, leftLowerRoll: 87, rightHandPitch: 20, leftHandPitch: -14 }],
    [.56, { chestPitch: -2, headRoll: 2, rightLowerRoll: -82, leftLowerRoll: 54,
      rightHandPitch: 12, leftHandPitch: -7 }],
    [1.02, {}],
  ] },
  ponder: { keys: [
    [0, {}], [.36, { chestRoll: -4, chestYaw: -6, headYaw: -14, headPitch: -4, headRoll: 7 }],
    [.89, { chestRoll: -3, chestYaw: -4, headYaw: -11, headPitch: -3, headRoll: 6 }],
    [1.62, {}],
  ] },
  puzzle: { face: "relaxed", facePeak: .20, faceWindow: [.52, .81], keys: [
    [0, {}], [.29, { chestRoll: 3, headRoll: -14, headYaw: 4 }],
    [.77, { chestRoll: 6, headRoll: -12, headPitch: 3 }],
    [1.46, {}],
  ] },
  reassure: { face: "relaxed", facePeak: .34, faceWindow: [.48, .99], keys: [
    [0, {}], [.33, { chestPitch: 5, headPitch: 4, headRoll: -2, rightLowerYaw: 2, rightLowerRoll: -10 }],
    [.64, { chestPitch: 6, headPitch: 5, headRoll: -4, rightLowerYaw: 4, rightLowerRoll: -24, rightHandPitch: 6 }],
    [.98, { chestPitch: 5, headPitch: 4, headRoll: -2, rightLowerYaw: 2, rightLowerRoll: -13, rightHandPitch: 4 }],
    [1.53, {}],
  ] },
  listen: { keys: [
    [0, {}], [.38, { chestPitch: 8, headPitch: 4 }], [1.08, { chestPitch: 8, headPitch: 5 }],
    [1.52, {}],
  ] },
  nod: { keys: [
    [0, {}], [.07, { chestPitch: 1, headPitch: -1 }],
    [.19, { headPitch: 12, chestPitch: 3 }], [.35, { headPitch: 5, chestPitch: 2.5 }],
    [.55, { headPitch: -1, chestPitch: .8 }], [.78, {}],
  ] },
  explain: { keys: [
    [0, {}], [.18, { rightUpperPitch: 2, rightUpperYaw: 7, rightUpperRoll: 2,
      rightLowerRoll: -32, chestYaw: 3 }],
    [.55, {
      rightUpperPitch: 4, rightUpperYaw: 12, rightUpperRoll: -5, rightLowerYaw: 13, rightLowerRoll: -117,
      chestYaw: 6, chestPitch: 4, rightHandPitch: 10, rightHandRoll: -7,
    }],
    [.80, { rightUpperPitch: 2, rightUpperYaw: 10, rightUpperRoll: -2,
      rightLowerYaw: 8, rightLowerRoll: -93, chestYaw: 4, chestPitch: 2, rightHandPitch: 15, rightHandRoll: -5 }],
    [1.22, {}],
  ] },
  contrast: { keys: [
    [0, {}], [.3, { chestYaw: 10, headYaw: -4, rightUpperYaw: 12, rightLowerRoll: -122, rightHandPitch: 14 }],
    [.63, { chestYaw: 1, headPitch: 3, rightLowerRoll: -46, leftLowerRoll: 42 }],
    [.96, { chestYaw: -10, headYaw: 4, leftUpperYaw: -12, leftLowerRoll: 132, leftHandPitch: -15 }],
    [1.6, {}],
  ] },
  lean: { keys: [
    [0, {}], [.38, { chestPitch: 14, chestYaw: -3, headPitch: -4, headRoll: 4 }],
    [.84, { chestPitch: 12, headPitch: -3, headYaw: 3, headRoll: 3 }], [1.47, {}],
  ] },
  aside: { keys: [
    [0, {}], [.38, { chestYaw: 7, headYaw: 16, headRoll: 3, headPitch: -2 }],
    [.75, { chestYaw: 3, headYaw: 9, headRoll: 2, headPitch: -1 }], [1.32, {}],
  ] },
  focus: { keys: [
    [0, {}], [.36, { chestYaw: 11, headYaw: 17, headPitch: 3 }],
    [1.14, { chestYaw: 9, headYaw: 15, headPitch: 2 }], [1.65, {}],
  ] },
  idleShift: { keys: [
    [0, {}], [.52, { chestYaw: -4, chestRoll: -6, headRoll: 5, headYaw: 4 }],
    [1.28, { chestYaw: -2, chestRoll: -4, headRoll: 3, headYaw: 2 }], [2.05, {}],
  ] },
};

const DEG = Math.PI / 180;
type BakedKey = { readonly time: number; readonly values: Float32Array; readonly slopes: Float32Array };
type BakedCard = {
  readonly keys: readonly BakedKey[]; readonly face: Face | null; readonly facePeak: number;
  readonly faceWindow?: Card["faceWindow"];
};
const bake = ({ keys, face, facePeak, faceWindow }: Card): BakedCard => {
  const baked = keys.map(([time, pose]) => ({
    time,
    values: Float32Array.from(STAGE_CHANNELS, (channel) => (pose[channel] ?? 0) * DEG),
    slopes: new Float32Array(STAGE_CHANNELS.length),
  }));
  for (let k = 1; k < baked.length - 1; k += 1) {
    const previous = baked[k - 1]!;
    const key = baked[k]!;
    const next = baked[k + 1]!;
    const before = key.time - previous.time;
    const after = next.time - key.time;
    for (let channel = 0; channel < key.values.length; channel += 1) {
      const left = (key.values[channel]! - previous.values[channel]!) / before;
      const right = (next.values[channel]! - key.values[channel]!) / after;
      if (left * right <= 0) continue;
      // Monotone cubic tangent: no stop at a waypoint heading in the same
      // direction, still zero at a reversal or when leaving/returning to rest.
      const w1 = 2 * after + before;
      const w2 = after + 2 * before;
      key.slopes[channel] = (w1 + w2) / (w1 / left + w2 / right);
    }
  }
  return { keys: baked, face: face ?? null, facePeak: facePeak ?? 0, faceWindow };
};
const BAKED = Object.fromEntries(
  Object.entries(CARDS).map(([id, card]) => [id, bake(card)]),
) as Readonly<Record<Exclude<StageMotionName, "wave">, BakedCard>>;

export type StageFrame = ExpressiveMotionFrame & Record<Channel, number> & {
  expressionGain: number;
  cueFace: Face | null;
  cueWeight: number;
};
export function createStageFrame(): StageFrame {
  const poses = Object.fromEntries(STAGE_CHANNELS.map((channel) => [channel, 0])) as Record<Channel, number>;
  return { ...poses, expressionGain: 1, cueFace: null, cueWeight: 0 };
}
export function clearStageFrame(frame: StageFrame): void {
  for (const channel of STAGE_CHANNELS) frame[channel] = 0;
  frame.cueFace = null;
  frame.cueWeight = 0;
}
export function stageDuration(id: StageMotionName): number {
  return id === "wave" ? 2.05 : (BAKED[id].keys.at(-1)?.time ?? 0);
}

export interface StageSampling {
  readonly amplitude: number;
  readonly compact: number;
  readonly direction: -1 | 1;
  readonly focusAmount: number;
  readonly attentionY: number;
  readonly mirror?: boolean;
}

const MIRRORED_CHANNELS = STAGE_CHANNELS.map((channel) => {
  const opposite = channel.startsWith("left") ? channel.replace(/^left/, "right")
    : channel.startsWith("right") ? channel.replace(/^right/, "left") : channel;
  return [STAGE_CHANNELS.indexOf(opposite as Channel), channel.endsWith("Pitch") ? 1 : -1] as const;
});

/** Sample an authored clip into a named additive target at a bounded local time. */
export function sampleStageMotion(id: StageMotionName, time: number, params: StageSampling, frame: StageFrame): void {
  clearStageFrame(frame);
  if (time <= 0 || time >= stageDuration(id)) return;
  if (id === "wave") {
    sampleWave(time, params, frame);
    return;
  }
  const card = BAKED[id];
  const end = card.keys.findIndex((key) => key.time >= time);
  const from = card.keys[end - 1]!;
  const to = card.keys[end]!;
  const span = to.time - from.time;
  const x = (time - from.time) / span;
  const mix = smooth(x);
  const tangentFrom = x * (1 - x) ** 2 * span;
  const tangentTo = x * x * (x - 1) * span;
  for (let i = 0; i < STAGE_CHANNELS.length; i += 1) {
    const channel = STAGE_CHANNELS[i]!;
    const mirrored = params.mirror ? MIRRORED_CHANNELS[i] : undefined;
    const sample = mirrored?.[0] ?? i;
    const sign = mirrored?.[1] ?? 1;
    const a = from.values[sample]!;
    const b = to.values[sample]!;
    const elbowBend = channel === "leftLowerRoll" || channel === "rightLowerRoll";
    // A narrow stage decreases reach but needs more elbow flex, not a uniform
    // scale that straightens the elbow and pushes the wrist outside the frame.
    const ratio = i < 6 ? 1 : elbowBend ? 1 + .31 * params.compact : 1 - .43 * params.compact;
    const value = (a + mix * (b - a) + tangentFrom * from.slopes[sample]! + tangentTo * to.slopes[sample]!)
      * params.amplitude * ratio * sign;
    frame[channel] = elbowBend ? Math.max(-2.66, Math.min(2.66, value)) || 0 : value || 0;
  }
  const tucked = (elbow: number): number => smooth((Math.abs(elbow) - .55) / 1.8) * params.compact;
  const rightTuck = tucked(frame.rightLowerRoll);
  const leftTuck = tucked(frame.leftLowerRoll);
  frame.rightUpperRoll += rightTuck * .31;
  frame.leftUpperRoll -= leftTuck * .31;
  frame.rightUpperYaw += rightTuck * .31;
  frame.leftUpperYaw -= leftTuck * .31;
  frame.rightLowerYaw += (.05 - frame.rightLowerYaw) * rightTuck;
  frame.leftLowerYaw += (-.05 - frame.leftLowerYaw) * leftTuck;
  frame.rightHandPitch += rightTuck * .26;
  frame.leftHandPitch -= leftTuck * .26;
  frame.rightHandRoll -= rightTuck * .24;
  frame.leftHandRoll += leftTuck * .24;
  // As the elbow opens/closes through a half bend, a roll-only gesture puts
  // the arm horizontally across the viewport. Move in a forward plane for
  // that arc on a narrow stage. Dissolve it as the hand reaches its peak pose.
  const closeReach = Math.max(params.compact, .12);
  const nearRight = forwardArc(frame.rightLowerRoll) * closeReach;
  const nearLeft = forwardArc(frame.leftLowerRoll) * closeReach;
  frame.rightUpperYaw += nearRight * .77;
  frame.leftUpperYaw -= nearLeft * .77;
  frame.rightUpperRoll += nearRight * .20;
  frame.leftUpperRoll -= nearLeft * .20;
  frame.rightLowerYaw += nearRight * .67;
  frame.leftLowerYaw -= nearLeft * .67;
  frame.rightHandPitch += nearRight * .30;
  frame.leftHandPitch -= nearLeft * .30;
  frame.rightHandRoll -= nearRight * .14;
  frame.leftHandRoll += nearLeft * .14;
  frame.cueFace = card.face;
  const faceShape = card.faceWindow
    ? smooth(time / card.faceWindow[0]) * smooth((stageDuration(id) - time) / (stageDuration(id) - card.faceWindow[1]))
    : 0;
  frame.cueWeight = Math.min(.8, card.facePeak * params.amplitude * faceShape);
  if (id === "focus") {
    frame.headYaw *= params.direction * params.focusAmount;
    frame.chestYaw *= params.direction * params.focusAmount;
    frame.headPitch = -frame.headPitch * params.attentionY * 4;
  }
}

function forwardArc(elbow: number): number {
  const fold = Math.abs(elbow);
  return smooth((fold - .14) / .48) * (1 - .58 * smooth((fold - 1.42) / 1.06));
}

function sampleWave(time: number, { amplitude, compact }: StageSampling, frame: StageFrame): void {
  const lift = smooth(time / .5) * smooth((2.05 - time) / .58);
  const swing = Math.sin(2 * Math.PI * 1.72 * Math.max(0, time - .32)) * smooth((time - .32) / .19);
  // Keep the proven pose geometry decoupled from preference-dependent oscillation.
  frame.rightUpperYaw = lift * .21;
  frame.rightUpperRoll = -lift * (.38 - .30 * compact + .055 * swing * amplitude);
  frame.rightLowerPitch = Math.sin(Math.PI * lift) * .96 * compact;
  frame.rightLowerYaw = lift * .11;
  frame.rightLowerRoll = lift * Math.max(-2.72, -2.35 - .3 * compact + (.31 - .22 * compact) * swing * amplitude);
  frame.rightHandPitch = lift * .9;
  frame.rightHandRoll = -lift * (.2 * compact + .26 * swing * amplitude);
  frame.chestYaw = lift * .045;
  frame.chestRoll = lift * .03 * amplitude;
  frame.headRoll = lift * -.038 * amplitude;
}

function smooth(value: number): number {
  const x = Math.max(0, Math.min(1, value));
  return x * x * (3 - 2 * x);
}
