import type { CharacterState } from "../types/character";
import type { StageMotionName } from "./stagecraftTypes";
import { damp } from "../utils/math";
import type { ExpressiveMotionFrame } from "./ExpressiveMotionController";

// Tuned in front, side and three-quarter views on the normalized rig. No
// inferred contact with furniture: the desk is part of a 2D background.
type Arm = readonly [
  upperPitch: number, upperYaw: number, upperRoll: number,
  lowerPitch: number, lowerYaw: number, lowerRoll: number,
  wristPitch: number, wristYaw: number, wristRoll: number,
];
const DEG = Math.PI / 180;
// A relaxed presentation gesture. A stage accent still owns the timing,
// side, lift and torso; its wide lateral sweep now bends forward instead.
const OFFER: Arm = [-7, 2, -7, -6, 109, -13, -62, -14, 4];
const PRESENT: Arm = [-7, 2, -5, -6, 118, 3, -46, -15, 21];
const RESTS: readonly { right: Arm; left: Arm; turn: number }[] = [
  { // Staggered in height AND depth so the fingers clear the other cuff.
    right: [-10, 2, -1, -14, 76, 41, 31, -26, 11],
    left: [-3, 1, 1, -2, 64, 34, 23, -14, 9], turn: 1.2,
  },
  {
    right: [-5, 0, 0, 1, 46, 26, 13, -6, 9],
    left: [5, 4, 0, 1, 20, 10, 22, -5, 6], turn: -3.7,
  },
  {
    right: [5, 4, 0, 1, 20, 10, 22, -5, 6],
    left: [4, 8, 0, 2, 29, 11, 18, -6, 7], turn: 3,
  },
];

function ease(t: number): number {
  const x = Math.min(1, Math.max(0, t));
  return x * x * (3 - 2 * x);
}

function poseArm(
  f: ExpressiveMotionFrame, side: "left" | "right", a: Arm, b: Arm,
  progress: number, start: number, lift: number, present: Arm | null,
): void {
  const sign = side === "right" ? 1 : -1;
  // Never stack two elbow bends. An authored gesture takes over its own
  // arm only; the other hand is free to stay in place.
  const roll = f[`${side}LowerRoll`] ?? 0;
  const bend = present ? ease(Math.abs(roll) / 2.05) : 0;
  const share = present ? 1 - bend : 1 - ease(Math.abs(roll) / 1.10);
  const base = (i: 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8, delay: number) =>
    ((a[i] + (b[i] - a[i]) * ease((progress - start - delay) / .72)) * share + (present?.[i] ?? 0) * bend) * DEG;
  const detail = present ? .12 : 1;

  f[`${side}UpperPitch`] = (f[`${side}UpperPitch`] ?? 0) + base(0, 0);
  f[`${side}UpperYaw`] = detail * f[`${side}UpperYaw`] + sign * base(1, 0);
  f[`${side}UpperRoll`] = detail * f[`${side}UpperRoll`] + sign * base(2, 0);
  f[`${side}LowerPitch`] = detail * (f[`${side}LowerPitch`] ?? 0) + base(3, .06);
  f[`${side}LowerYaw`] = detail * f[`${side}LowerYaw`] + sign * (base(4, .06) + lift * share);
  f[`${side}LowerRoll`] = (present ? 0 : roll) + sign * base(5, .06);
  f[`${side}HandPitch`] = detail * (f[`${side}HandPitch`] ?? 0) + base(6, .13);
  f[`${side}HandYaw`] = detail * (f[`${side}HandYaw`] ?? 0) + sign * base(7, .13);
  f[`${side}HandRoll`] = detail * (f[`${side}HandRoll`] ?? 0) + sign * base(8, .13);
  f[`${side}Curl`] = share + (1 - share) * (present ? .63 : .22);
}

const STILL: ExpressiveMotionFrame = {
  headPitch: 0, headYaw: 0, headRoll: 0, chestPitch: 0, chestYaw: 0, chestRoll: 0,
  leftUpperYaw: 0, leftUpperRoll: 0, rightUpperYaw: 0, rightUpperRoll: 0,
  leftLowerYaw: 0, rightLowerPitch: 0, rightLowerYaw: 0, rightLowerRoll: 0, rightHandPitch: 0, rightHandRoll: 0,
};

/** One shared rest layer underneath both directors, including their off state. */
export class RoomPosture {
  public composing = false;
  public listening = false;
  public speaking = false;
  public attending = false;
  public reduced = false;
  public frequency = 1;
  private source = 0;
  private target = 0;
  private progress = 1;
  private wait = 0;
  private listen = 0;
  private thought = 0;
  private voice = 0;
  private duration = 2;
  private gestureArm: Arm | null = null;

  public constructor(private readonly random: () => number = Math.random) {
    this.reset();
  }

  public reset(): void {
    this.source = this.target = 0;
    this.progress = 1;
    this.gestureArm = null;
    this.cancel();
  }

  public cancel(): void {
    // Interrupt activity, not the underlying resting pose.
    this.wait = 13 + this.random() * 10;
    this.listen = this.thought = this.voice = 0;
    this.composing = this.listening = this.speaking = this.attending = false;
  }

  public update(
    elapsed: number, state: CharacterState, direction: Readonly<ExpressiveMotionFrame> | null, cue: StageMotionName | null = null,
  ): ExpressiveMotionFrame {
    const dt = Math.min(.2, Math.max(0, elapsed));
    const listening = this.listening || state === "listening";
    const speaking = this.speaking || state === "speaking";
    const thinking = state === "thinking";
    const busy = this.composing || this.attending || listening || speaking || thinking || cue !== null || state === "error";
    // No catch-up on wake. Finish an existing transfer; never start a new
    // one in a phrase, during shared attention, or just as the user stops.
    if (busy) this.wait = Math.max(6, this.wait);
    if (!this.reduced) {
      if (this.progress < 1) this.progress = Math.min(1, this.progress + dt / this.duration);
      else if (!busy && this.frequency >= .22) {
        this.wait -= dt * Math.min(1.3, this.frequency);
        if (this.wait <= 0) {
          this.source = this.target;
          this.target = (this.source + (this.random() < .5 ? 1 : 2)) % RESTS.length;
          this.duration = 1.85 + .65 * this.random();
          this.progress = 0;
          this.wait = 14 + 12 * this.random();
        }
      }
    }
    this.listen = damp(this.listen, !this.reduced && listening ? 1 : 0, 3.8, dt);
    this.thought = damp(this.thought, !this.reduced && thinking ? 1 : 0, 3, dt);
    this.voice = damp(this.voice, !this.reduced && speaking ? 1 : 0, 4, dt);
    // Both directors reuse their output buffers. Keep this layer out of
    // their next frame/crossfade, and do not carry optional face channels.
    const f = { ...(direction ?? STILL) };
    const a = RESTS[this.source]!, b = RESTS[this.target]!;
    const turn = (a.turn + (b.turn - a.turn) * ease(this.progress / .78)) * DEG;
    f.chestYaw += turn;
    f.chestRoll -= turn * .37;
    f.headYaw -= turn * .72;
    f.headRoll += turn * .24 - .024 * this.listen;
    f.chestPitch += .012 * this.listen;
    // Release the upper hand first, settle it last on the way back.
    // The director clears its cue ID at the START of a release. Preserve
    // the arm plane until its actual output has faded; otherwise a bent
    // forearm would swing out sideways on a stop or listening interrupt.
    if (cue === "explain" || cue === "contrast") this.gestureArm = OFFER;
    else if (cue === "delight" || cue === "welcome" || cue === "surprise" || cue === "reassure") {
      this.gestureArm = PRESENT;
    } else if (cue === "wave" || !direction || Math.max(Math.abs(f.rightLowerRoll), Math.abs(f.leftLowerRoll ?? 0)) < .01) {
      this.gestureArm = null;
    }
    const present = this.gestureArm;
    poseArm(f, "right", a.right, b.right, this.progress, this.target === 0 ? .14 : .02, .063 * this.voice + .082 * this.thought, present);
    poseArm(f, "left", a.left, b.left, this.progress, this.target === 0 ? .02 : .14, .048 * this.listen, present);
    return f;
  }
}
