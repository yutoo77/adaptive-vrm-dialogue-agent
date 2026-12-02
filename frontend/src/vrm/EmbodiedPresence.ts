import { damp } from "../utils/math";

export type QuietInput = "composing" | "recognizing";
export type PresencePhase = "neutral" | QuietInput | "listening" | "thinking" | "speaking" | "between-phrases" | "settling";
export const SPEECH_SETTLE_SECONDS = .7;

export interface PresenceFrame {
  readonly chestPitch: number;
  readonly headPitch: number;
  readonly headRoll: number;
  readonly headYaw: number;
  readonly gazeX: number;
  readonly gazeY: number;
  readonly ambientWeight: number;
}

type PresenceOptions = {
  readonly intensity: number;
  readonly partnerVisible: boolean;
  readonly allowGlance: boolean;
  readonly restrained: boolean;
  readonly followPhrase?: boolean;
};

// Three small, different returns to the partner; never a looping "thinking" gesture.
const THOUGHTS = [
  { delay: 1.12, length: 4.05, yaw: -.061, roll: .021, pitch: .02, x: -.063, y: -.052 },
  { delay: 1.36, length: 3.55, yaw: .048, roll: -.013, pitch: .029, x: .051, y: -.031 },
  { delay: 1.25, length: 3.34, yaw: -.012, roll: .006, pitch: .049, x: -.011, y: -.068 },
] as const;

function until(value: number): number {
  return Math.min(1, Math.max(0, value));
}

function eased(value: number): number {
  const t = until(value);
  return t * t * (3 - 2 * t);
}

/** Quiet posture between one-shot authored gestures; never infers user emotion. */
export class EmbodiedPresence {
  private phase: PresencePhase = "neutral";
  private age = 0;
  private thoughtIndex = 0;
  private glanced = false;
  private glanceInterrupted = false;
  private speechAge = 0;
  private readonly pose = {
    chestPitch: 0, headPitch: 0, headRoll: 0, headYaw: 0, gazeX: 0, gazeY: 0, ambientWeight: 1,
  };
  private readonly phaseEntry = { ...this.pose };

  public reset(): void {
    this.changePhase("neutral");
    Object.assign(this.pose, {
      chestPitch: 0, headPitch: 0, headRoll: 0, headYaw: 0, gazeX: 0, gazeY: 0, ambientWeight: 1,
    });
  }

  public update(delta: number, phase: PresencePhase, options: PresenceOptions): PresenceFrame {
    const { intensity, partnerVisible, restrained } = options;
    if (phase !== this.phase) this.changePhase(phase);
    this.age += delta;
    let chest = 0;
    let pitch = 0;
    let roll = 0;
    let yaw = 0;
    let lookX = 0;
    let lookY = 0;
    let ambient = 1;
    const holdsPrevious = phase === "between-phrases" || phase === "settling";
    if (phase === "listening") {
      const lean = eased(this.age / .42) * (1 - eased((this.age - .50) / .98));
      chest = .034 + .027 * lean + Math.sin(this.age * 1.24) * .005;
      pitch = .012 + .019 * lean;
      roll = .009 * (1 - lean);
      ambient = .34;
    } else if (phase === "composing") {
      // A draft is not an utterance. Quietly share the pause, without an arm
      // gesture or moving the eyes down to "read" an unsent message.
      chest = .012;
      pitch = .009;
      ambient = .63;
    } else if (phase === "recognizing") {
      // Keep the listening posture briefly while the voice is decoded.
      // Eye contact here distinguishes waiting from reasoning about a reply.
      const release = 1 - eased((this.age - .18) / .7);
      chest = .024 + .014 * release;
      pitch = .012 + .010 * release;
      ambient = .44;
    } else if (phase === "thinking") {
      // A brief answer doesn't break eye contact. If focus is taken over, don't
      // pick up the old glance when that target goes away.
      if (!partnerVisible || !options.allowGlance) this.glanceInterrupted = true;
      const thought = THOUGHTS[this.thoughtIndex]!;
      const progress = until((this.age - thought.delay) / thought.length);
      const glance = this.glanceInterrupted || progress >= 1 ? 0 : Math.sin(Math.PI * progress) ** 2;
      if (glance > .18) this.glanced = true;
      chest = .012 + Math.sin(this.age) * .004 + glance * .012;
      pitch = .010 + thought.pitch * glance;
      roll = thought.roll * glance;
      yaw = thought.yaw * glance;
      lookX = thought.x * glance;
      lookY = thought.y * glance;
      ambient = .39 + .16 * glance;
    } else if (phase === "speaking") {
      this.speechAge += delta;
      chest = .015 + .008 * Math.sin(this.speechAge * 1.8);
      if (options.followPhrase && this.speechAge < .90) {
        // A little anticipation underneath the gesture-free first phrase.
        // Re-entries from sentence gaps keep a continuous breathing pose.
        chest += .019 * Math.sin(Math.PI * this.speechAge / .90) ** 2;
      }
      ambient = .76;
    } else if (holdsPrevious) {
      // During gaps hold only the continuous pose, not the expressive card.
      // Completion unwinds the held pose instead of starting a forward lean.
      const gap = phase === "between-phrases";
      const release = gap ? 1 - .16 * eased((this.age - .16) / .33) : 1 - eased(this.age / SPEECH_SETTLE_SECONDS);
      chest = this.phaseEntry.chestPitch * release;
      pitch = this.phaseEntry.headPitch * release;
      roll = this.phaseEntry.headRoll * release;
      yaw = this.phaseEntry.headYaw * release;
      ambient = gap ? Math.min(.72, this.phaseEntry.ambientWeight) : 1 - (1 - this.phaseEntry.ambientWeight) * release;
    }
    const pose = this.pose;
    const scale = intensity * (restrained ? .70 : 1);
    const postureScale = holdsPrevious ? 1 : scale;
    pose.chestPitch = damp(pose.chestPitch, chest * postureScale, 4.1, delta);
    pose.headPitch = damp(pose.headPitch, pitch * postureScale, 4.5, delta);
    pose.headRoll = damp(pose.headRoll, roll * postureScale, 4.5, delta);
    pose.headYaw = damp(pose.headYaw, yaw * postureScale, 4.5, delta);
    pose.gazeX = damp(pose.gazeX, partnerVisible ? lookX * scale : 0, 4.1, delta);
    pose.gazeY = damp(pose.gazeY, partnerVisible ? lookY * scale : 0, 4.1, delta);
    pose.ambientWeight = damp(pose.ambientWeight, partnerVisible ? ambient : 1, 4.1, delta);
    return pose;
  }

  private changePhase(phase: PresencePhase): void {
    Object.assign(this.phaseEntry, this.pose);
    if (this.phase === "thinking" && this.glanced) this.thoughtIndex = (this.thoughtIndex + 1) % THOUGHTS.length;
    if (phase !== "speaking" && phase !== "between-phrases") this.speechAge = 0;
    this.phase = phase;
    this.age = 0;
    this.glanced = false;
    this.glanceInterrupted = false;
  }
}
