import type { FacePoseObservation } from "./FacePoseObservation";

interface Sample extends FacePoseObservation {
  readonly atMs: number;
}

const MAX_FRAME_GAP_MS = 375;
const BASELINE_SPAN_MS = 330;
const BASELINE_DRIFT_DEG = 3.8;
const DIP_DEG = 9.5;
const HOLD_DIP_DEG = 7.2;
const RETURN_DEG = 4.1;
const MIN_DIP_SUPPORT_MS = 110;
const MIN_RETURN_SUPPORT_MS = 80;
const MAX_NOD_MS = 1350;

function isUsable({ x, y, size, pitch, yaw, roll }: FacePoseObservation): boolean {
  return [x, y, size, pitch, yaw, roll].every(Number.isFinite) && x > 0.06 && x < 0.94 && y > 0.06 && y < 0.94
    && size >= 0.045 && size <= 0.65 && Math.abs(yaw) <= 42 && Math.abs(roll) <= 30 && Math.abs(pitch) <= 55;
}

/** Detect a stable baseline → down → return sequence, rather than a static head angle. */
export class HeadNodDetector {
  private baseline: Sample | null = null;
  private dipStartedAt: number | null = null;
  private lastSupportedDipAt = -Infinity;
  private deepest = 0;
  private returnStartedAt: number | null = null;
  private previous: Sample | null = null;
  private calibration: Sample[] = [];
  private nextAtMs = -Infinity;
  private lastAtMs = -Infinity;

  public observe(sample: FacePoseObservation | null, atMs: number): number | null {
    if (!Number.isFinite(atMs) || atMs <= this.lastAtMs) return null;
    this.lastAtMs = atMs;
    if (!sample || !isUsable(sample)) {
      this.reset();
      return null;
    }
    const current: Sample = { ...sample, atMs };
    const previous = this.previous;
    if (previous && (
      atMs - previous.atMs > MAX_FRAME_GAP_MS
      || Math.hypot(sample.x - previous.x, sample.y - previous.y) > previous.size * 0.65
      || sample.size > previous.size * 1.35 || sample.size < previous.size * 0.74
    )) this.reset();
    this.previous = current;

    if (!this.baseline) {
      if (atMs >= this.nextAtMs) this.calibrate(current);
      return null;
    }
    const base = this.baseline;
    if (Math.abs(sample.yaw - base.yaw) > 13 || Math.abs(sample.roll - base.roll) > 11
      || Math.abs(sample.x - base.x) > base.size * 0.5 || Math.abs(sample.y - base.y) > base.size * 0.8
      || sample.size > base.size * 1.30 || sample.size < base.size * 0.75) {
      this.reset();
      this.previous = current;
      return null;
    }

    const delta = sample.pitch - base.pitch;
    if (this.dipStartedAt === null) {
      if (delta >= DIP_DEG) {
        this.dipStartedAt = atMs;
        this.lastSupportedDipAt = atMs;
        this.deepest = delta;
      } else if (delta >= -RETURN_DEG && delta <= RETURN_DEG) {
        // Slowly follow a quiet posture, never chase a candidate dip.
        this.baseline = { ...base, pitch: base.pitch * 0.92 + sample.pitch * 0.08 };
      } else if (delta < -DIP_DEG) {
        // A lasting change in camera/head baseline should be calibrated afresh.
        this.reset();
        this.previous = current;
      }
      return null;
    }
    if (atMs - this.dipStartedAt > MAX_NOD_MS) {
      this.reset();
      this.previous = current;
      return null;
    }
    if (delta >= HOLD_DIP_DEG) {
      this.lastSupportedDipAt = atMs;
      this.deepest = Math.max(this.deepest, delta);
      this.returnStartedAt = null;
      return null;
    }
    if (this.lastSupportedDipAt - this.dipStartedAt < MIN_DIP_SUPPORT_MS) {
      // Waiting while the face has already risen must not count as dip support.
      this.clearCandidate();
      return null;
    }
    if (Math.abs(delta) > RETURN_DEG) {
      this.returnStartedAt = null;
      return null;
    }
    this.returnStartedAt ??= atMs;
    if (atMs - this.returnStartedAt < MIN_RETURN_SUPPORT_MS) return null;

    const supported = atMs - this.dipStartedAt >= 260;
    const confidence = Math.min(0.95, 0.68 + Math.max(0, this.deepest - DIP_DEG) / 45);
    this.reset();
    this.previous = current;
    if (!supported) return null;
    this.nextAtMs = atMs + 2300;
    return confidence;
  }

  public discardEvidence(): void {
    this.reset();
  }

  private calibrate(sample: Sample): void {
    this.calibration.push(sample);
    this.calibration = this.calibration.filter(({ atMs }) => sample.atMs - atMs <= 850).slice(-9);
    if (this.calibration.length < 4 || sample.atMs - this.calibration[0]!.atMs < BASELINE_SPAN_MS) return;
    for (const key of ["pitch", "yaw", "roll"] as const) {
      const values = this.calibration.map((s) => s[key]);
      if (Math.max(...values) - Math.min(...values) > BASELINE_DRIFT_DEG) {
        this.calibration.shift();
        return;
      }
    }
    const values = this.calibration.map((s) => s.pitch).sort((a, b) => a - b);
    this.baseline = { ...sample, pitch: values[Math.floor(values.length / 2)]! };
    this.calibration = [];
  }

  private reset(): void {
    this.baseline = null;
    this.clearCandidate();
    this.previous = null;
    this.calibration = [];
  }

  private clearCandidate(): void {
    this.dipStartedAt = null;
    this.lastSupportedDipAt = -Infinity;
    this.deepest = 0;
    this.returnStartedAt = null;
  }
}

export const SYNTHETIC_NOD_PITCH = [0, 0.4, -0.6, 0.3, 0, 5, 13, 16, 6, 2, 0] as const;
