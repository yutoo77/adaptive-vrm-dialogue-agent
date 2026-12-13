import type { IdleMotionFrame, MotionPreset } from "../types/character";
import { damp } from "../utils/math";

type RandomSource = () => number;

export class IdleMotionController {
  private elapsed = 0;
  private realSeconds = 0;
  private nextBlinkAt = 2.8;
  private blinkStartedAt: number | null = null;
  private reducedMotion = false;
  private continuityScale = 1;
  private body: { speed: number; breath: number; sway: number; bounce: number } | null = null;

  public constructor(private readonly random: RandomSource = Math.random) {
    this.scheduleNextBlink();
  }

  public setReducedMotion(enabled: boolean): void {
    this.reducedMotion = enabled;
  }

  public setContinuityScale(scale: number): void {
    this.continuityScale = Math.max(0.4, Math.min(1.2, scale));
  }

  public reset(): void {
    this.elapsed = 0;
    this.realSeconds = 0;
    this.body = null;
    this.blinkStartedAt = null;
    this.scheduleNextBlink();
  }

  public update(delta: number, preset: MotionPreset, blinkDelta = delta): IdleMotionFrame {
    const dt = Math.max(0, delta);
    // Cap physics separately: a slow renderer shouldn't stretch a blink.
    this.realSeconds += Math.max(0, blinkDelta);
    const motionFactor = (this.reducedMotion ? 0.18 : 1) * this.continuityScale;
    const blinkWeight = this.updateBlink(preset.blink);
    const body = this.body ??= {
      speed: preset.speed,
      breath: preset.breath * motionFactor,
      sway: preset.sway * motionFactor,
      bounce: preset.bounce * motionFactor,
    };
    body.speed = damp(body.speed, preset.speed, 4.4, dt);
    body.breath = damp(body.breath, preset.breath * motionFactor, 4.4, dt);
    body.sway = damp(body.sway, preset.sway * motionFactor, 4.4, dt);
    body.bounce = damp(body.bounce, preset.bounce * motionFactor, 4.4, dt);
    this.elapsed += dt * body.speed;

    const breathOffset = Math.sin(this.elapsed * 1.55) * 0.0065 * body.breath;
    const swayAngle =
      (Math.sin(this.elapsed * 0.47) * 0.006 + Math.sin(this.elapsed * 0.21 + 0.8) * 0.003) *
      body.sway;
    const bounceOffset =
      Math.max(0, Math.sin(this.elapsed * 2.2)) * 0.0035 * body.bounce;

    return { breathOffset, swayAngle, bounceOffset, blinkWeight };
  }

  private updateBlink(blinkIntensity: number): number {
    if (this.blinkStartedAt === null && this.realSeconds >= this.nextBlinkAt) {
      this.blinkStartedAt = this.realSeconds;
    }

    if (this.blinkStartedAt === null) return 0;

    const duration = 0.17;
    const progress = (this.realSeconds - this.blinkStartedAt) / duration;
    if (progress >= 1) {
      this.blinkStartedAt = null;
      this.scheduleNextBlink(blinkIntensity);
      return 0;
    }

    return Math.sin(Math.PI * progress) * blinkIntensity;
  }

  private scheduleNextBlink(blinkRate = 1): void {
    const interval = (2.4 + this.random() * 3.3) / Math.max(.72, blinkRate);
    this.nextBlinkAt = this.realSeconds + interval;
  }
}
