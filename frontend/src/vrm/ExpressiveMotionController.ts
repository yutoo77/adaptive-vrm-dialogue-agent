import type { CharacterState, PerformanceGesture } from "../types/character";

export interface ExpressiveMotionFrame {
  chestPitch: number;
  chestYaw: number;
  chestRoll: number;
  headPitch: number;
  headYaw: number;
  headRoll: number;
  leftUpperPitch?: number;
  leftUpperYaw: number;
  leftUpperRoll: number;
  rightUpperPitch?: number;
  rightUpperYaw: number;
  rightUpperRoll: number;
  leftLowerYaw: number;
  leftLowerPitch?: number;
  leftLowerRoll?: number;
  rightLowerPitch: number;
  rightLowerYaw: number;
  rightLowerRoll: number;
  leftHandPitch?: number;
  leftHandYaw?: number;
  leftHandRoll?: number;
  rightHandPitch: number;
  rightHandYaw?: number;
  rightHandRoll: number;
  leftCurl?: number;
  rightCurl?: number;
  expressionGain?: number;
  cueFace?: "happy" | "relaxed" | "surprised" | null;
  cueWeight?: number;
}

type Attention = { readonly x: number; readonly y: number };

const REST_FRAME: Readonly<ExpressiveMotionFrame> = Object.freeze({
  chestPitch: 0, chestYaw: 0, chestRoll: 0, headPitch: 0, headYaw: 0, headRoll: 0,
  leftUpperYaw: 0, leftUpperRoll: 0, rightUpperYaw: 0, rightUpperRoll: 0,
  leftLowerYaw: 0, rightLowerPitch: 0, rightLowerYaw: 0, rightLowerRoll: 0, rightHandPitch: 0, rightHandRoll: 0,
});
const WAVE_DURATION = 2.05;
const WAVE_COOLDOWN = 5.5;
const ATTENTION_DURATION = 4;
const IDLE_DELAY = 12;
const LAP = Math.PI * 2;

/** Bounded local stage directions; contains no VRM, vocabulary, or model-provider dependencies. */
export class ExpressiveMotionController {
  private readonly frame: ExpressiveMotionFrame = { ...REST_FRAME };
  private enabled = false;
  private reduced = false;
  private elapsed = 0;
  private strength = 1;
  private compactness = 0;
  private listening = false;
  private speakingSince: number | null = null;
  private wave: { readonly at: number; readonly strength: number } | null = null;
  private nextWaveAt = 0;
  private attention: { readonly target: Attention; readonly until: number } | null = null;
  private nextIdleAt = IDLE_DELAY;
  private idleCount = 0;
  private accent: { readonly at: number; readonly intensity: number; readonly gesture: PerformanceGesture } | null = null;

  public setEnabled(enabled: boolean): void {
    if (enabled === this.enabled) return;
    this.enabled = enabled;
    this.cancel();
  }

  public setReducedMotion(reduced: boolean): void {
    if (reduced === this.reduced) return;
    this.reduced = reduced;
    this.cancel();
  }

  public setStrength(strength: number): void {
    this.strength = finiteClamp(strength, 0.65, 1.2, 1);
  }

  public setViewAspect(aspect: number): void {
    this.compactness = finiteClamp((0.94 - aspect) / 0.38, 0, 1);
  }

  public setListening(listening: boolean): void {
    this.listening = listening;
    if (listening) this.wave = null;
  }

  public setSpeaking(speaking: boolean): void {
    if (speaking && this.speakingSince === null) {
      this.speakingSince = this.elapsed;
      this.wave = null;
    } else if (!speaking) {
      this.speakingSince = null;
    }
  }

  public setAttention(target: Attention | null): void {
    this.attention = target && Number.isFinite(target.x) && Number.isFinite(target.y)
      ? {
        target: { x: finiteClamp(target.x, -0.35, 0.35), y: finiteClamp(target.y, -0.25, 0.25) },
        until: this.elapsed + ATTENTION_DURATION,
      }
      : null;
  }

  public reactToWave(state: CharacterState, strength = 0.9): boolean {
    if (
      !this.enabled || this.reduced || !allowsWave(state) || this.listening || this.speakingSince !== null ||
      this.elapsed < this.nextWaveAt || this.attention
    ) return false;
    this.wave = { at: this.elapsed, strength: finiteClamp(strength, 0.65, 1.2, 0.9) };
    this.nextWaveAt = this.elapsed + WAVE_COOLDOWN;
    this.nextIdleAt = this.elapsed + IDLE_DELAY;
    return true;
  }

  public emphasize(gesture: PerformanceGesture, intensity: number): void {
    if (!this.enabled || this.reduced) return;
    if (gesture === "none") {
      this.accent = null;
      return;
    }
    this.accent = { at: this.elapsed, intensity: finiteClamp(intensity, 0, 1), gesture };
  }

  public cancel(): void {
    this.listening = false;
    this.speakingSince = null;
    this.wave = null;
    this.attention = null;
    this.accent = null;
    this.nextIdleAt = this.elapsed + IDLE_DELAY;
  }

  /** Returned buffer is valid until the next update. The render path allocates no pose per frame. */
  public update(delta: number, state: CharacterState): Readonly<ExpressiveMotionFrame> | null {
    this.elapsed += finiteClamp(delta, 0, 0.25);
    if (!this.enabled || this.reduced) return null;
    const frame = Object.assign(this.frame, REST_FRAME);
    if (this.attention && this.elapsed >= this.attention.until) this.attention = null;
    const quiet = state === "cautious" || state === "gentle";
    const thinking = state === "thinking" || state === "confused";
    const listening = this.listening || state === "listening";
    const speaking = this.speakingSince !== null || state === "speaking";
    const attending = this.attention !== null;
    if (!allowsWave(state) || listening || speaking || attending) this.wave = null;
    if (state === "error") {
      this.cancel();
      return frame;
    }

    if (this.wave) {
      this.applyWave(this.wave, quiet);
      return frame;
    }

    if (listening) {
      frame.chestPitch = 0.065 * this.strength;
      frame.headPitch = 0.033 * this.strength;
    } else if (thinking) {
      frame.chestPitch = 0.028 * this.strength;
      frame.chestRoll = -0.023 * this.strength;
      frame.headRoll = -0.052 * this.strength;
    } else if (speaking && !quiet) {
      this.applySpeech(state, frame, !attending);
    }

    if (this.accent) {
      const phase = (this.elapsed - this.accent.at) / 0.86;
      if (phase >= 1 || listening || thinking) this.accent = null;
      else if (!quiet && !attending) {
        const amount = Math.sin(Math.PI * phase) * this.accent.intensity * this.strength;
        const bright = this.accent.gesture === "soft_bounce";
        frame.chestPitch += amount * (bright ? 0.047 : 0.025);
        frame.chestRoll += amount * (this.accent.gesture === "head_tilt" ? -0.036 : 0.016);
        if (bright) {
          frame.leftUpperRoll += amount * 0.10;
          frame.rightUpperRoll -= amount * 0.10;
        }
      }
    }

    if (this.attention) {
      const { x, y } = this.attention.target;
      // A glance toward a shared UI panel, not a reconstruction of the object's 3D location.
      frame.headYaw = x * 0.31;
      frame.headPitch -= y * 0.16;
      frame.chestYaw = x * 0.11;
    } else if (state === "idle" && !listening && !thinking && !speaking && !this.accent) {
      this.applyIdle(frame);
    }
    if (state !== "idle" || listening || thinking || speaking || attending) {
      this.nextIdleAt = this.elapsed + IDLE_DELAY;
    }
    return frame;
  }

  private applyWave(wave: NonNullable<ExpressiveMotionController["wave"]>, quiet: boolean): void {
    const t = this.elapsed - wave.at;
    if (t >= WAVE_DURATION) {
      this.wave = null;
      return;
    }
    const lift = smooth(t / 0.5) * smooth((WAVE_DURATION - t) / 0.58);
    const swing = Math.sin(LAP * 1.72 * Math.max(0, t - 0.32)) * smooth((t - 0.32) / 0.19);
    const amount = Math.min(1.2, this.strength * wave.strength) * (quiet ? 0.74 : 1);
    const frame = this.frame;
    // VRM normalized T-pose: mirror from the right arm's negative X rest axis.
    // Keep the elbow closer to the torso in tall viewports instead of widening the camera.
    frame.rightUpperYaw = lift * 0.21;
    frame.rightUpperRoll = -lift * (0.38 - 0.30 * this.compactness + 0.055 * swing * amount);
    frame.rightLowerPitch = Math.sin(Math.PI * lift) * 0.96 * this.compactness;
    frame.rightLowerYaw = lift * 0.11;
    frame.rightLowerRoll = lift * finiteClamp(
      -2.35 - 0.30 * this.compactness + (0.31 - 0.22 * this.compactness) * swing * amount, -2.72, 0,
    );
    frame.rightHandPitch = lift * 0.9;
    frame.rightHandRoll = -lift * (0.20 * this.compactness + 0.26 * swing * amount);
    frame.chestYaw = lift * 0.045;
    frame.chestRoll = lift * 0.03 * amount;
    frame.headRoll = lift * -0.038 * amount;
  }

  private applySpeech(state: CharacterState, frame: ExpressiveMotionFrame, hands: boolean): void {
    const t = this.speakingSince === null ? 0 : this.elapsed - this.speakingSince;
    const warm = state === "happy" || state === "curious";
    const emphasis = (pulse(t, 0.14, 0.88) + pulse(t, 2.5, 0.96) * 0.58) * this.strength;
    frame.chestPitch = 0.023 + emphasis * (warm ? 0.045 : 0.027);
    frame.chestRoll = emphasis * -0.026;
    if (!hands) return;
    const right = warm ? 1 : 0.62;
    frame.rightUpperYaw = emphasis * 0.16 * right;
    frame.rightUpperRoll = emphasis * -0.11 * right;
    frame.rightLowerYaw = emphasis * 0.16 * right;
    if (warm) {
      frame.leftUpperYaw = emphasis * -0.09;
      frame.leftUpperRoll = emphasis * 0.055;
      frame.leftLowerYaw = emphasis * -0.11;
    }
  }

  private applyIdle(frame: ExpressiveMotionFrame): void {
    if (this.elapsed < this.nextIdleAt) return;
    const t = this.elapsed - this.nextIdleAt;
    const amount = pulse(t, 0, 2.3) * this.strength;
    const side = this.idleCount % 2 === 0 ? 1 : -1;
    frame.chestRoll = 0.035 * amount * side;
    frame.chestYaw = 0.033 * amount * side;
    frame.headYaw = 0.06 * amount * side;
    if (t >= 2.3) {
      this.idleCount += 1;
      this.nextIdleAt = this.elapsed + IDLE_DELAY + (this.idleCount % 3) * 1.4;
    }
  }
}

function finiteClamp(value: number, minimum: number, maximum: number, fallback = 0): number {
  return Number.isFinite(value) ? Math.max(minimum, Math.min(maximum, value)) : fallback;
}

function allowsWave(state: CharacterState): boolean {
  // "explaining" is the completed neutral performance, not an active LLM or audio job.
  return state === "idle" || state === "explaining" || state === "happy" || state === "curious" || state === "gentle";
}

function smooth(value: number): number {
  const x = Math.max(0, Math.min(1, value));
  return x * x * (3 - 2 * x);
}

function pulse(time: number, start: number, duration: number): number {
  const t = (time - start) / duration;
  return t > 0 && t < 1 ? Math.sin(Math.PI * t) ** 2 : 0;
}
